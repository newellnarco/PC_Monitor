"""A fake OpenRGB SDK server and controller data shaped like the Office PC's board
(DESIGN.md F24). Used by the unit and integration tests."""
import socket
import struct
import threading
import time

import rgb_control as r


def mode(name, flags, color_mode, colors=0, bmin=0, bmax=10, smin=0, smax=2, value=0):
    return {"name": name, "value": value, "flags": flags, "speed_min": smin, "speed_max": smax,
            "brightness_min": bmin, "brightness_max": bmax, "colors_min": colors,
            "colors_max": colors, "speed": min(max(1, smin), smax), "brightness": bmax,
            "direction": 0,
            "color_mode": color_mode, "colors": [(0, 0, 0)] * colors}


def board(active=2, rainbow_leds=0, static_color_mode=None):
    """MS-7D19 as OpenRGB 1.1 reports it (trimmed to four modes).

    `static_color_mode=r.COLOR_MODE_RANDOM` gives Static the color mode the real board
    reports, which its own flags don't allow (PCM-READ-011)."""
    return {
        "type": r.DEVICE_TYPE_MOTHERBOARD,
        "name": "MSI MPG B560I GAMING EDGE WIFI (MS-7D19)",
        "vendor": "MSI", "description": "MSI Mystic Light Device (185-byte)", "version": "",
        "serial": "", "location": "HID",
        "active_mode": active,
        "modes": [
            mode("Direct", 0x20, r.COLOR_MODE_PER_LED, bmin=10, bmax=10, smax=0),
            mode("Static", 0x130, r.COLOR_MODE_PER_LED if static_color_mode is None
                 else static_color_mode, smax=0),
            mode("Rainbow wave", 0x191, r.COLOR_MODE_RANDOM),
            mode("Breathing", 0x131, r.COLOR_MODE_PER_LED),
        ],
        "zones": [
            {"name": "JRGB1", "type": 0, "leds_min": 1, "leds_max": 1, "leds_count": 1},
            {"name": "JRAINBOW1", "type": 1, "leds_min": 0, "leds_max": 200,
             "leds_count": rainbow_leds},
        ],
        "leds": ["JRGB1"] + ["JRAINBOW1 LED %d" % i for i in range(rainbow_leds)],
        "colors": [(0, 0, 0)] * (1 + rainbow_leds),
    }


def gpu():
    return {"type": 2, "name": "NVIDIA GeForce RTX 3090 Ti FE", "vendor": "NVIDIA",
            "description": "", "version": "", "serial": "", "location": "I2C",
            "active_mode": 1,
            "modes": [mode("Off", 0, 0, bmax=0, smax=0), mode("Direct", 0x30, 1, bmax=100, smax=0)],
            "zones": [{"name": "0 - RGBW", "type": 0, "leds_min": 1, "leds_max": 1,
                       "leds_count": 1}],
            "leds": ["Logo"], "colors": [(0, 0, 0)]}


def pack_controller(c, version=4):
    """The inverse of rgb_control.parse_controller, as OpenRGB lays the data out."""
    s = r.pack_string
    out = struct.pack("<i", c["type"]) + s(c["name"])
    if version >= 1:
        out += s(c["vendor"])
    out += s(c["description"]) + s(c["version"]) + s(c["serial"]) + s(c["location"])
    out += struct.pack("<Hi", len(c["modes"]), c["active_mode"])
    out += b"".join(r.pack_mode(m, version) for m in c["modes"])
    out += struct.pack("<H", len(c["zones"]))
    for z in c["zones"]:
        out += s(z["name"]) + struct.pack("<iIIIH", z["type"], z["leds_min"], z["leds_max"],
                                          z["leds_count"], 0)
        if version >= 4:
            out += struct.pack("<H", 0)
    out += struct.pack("<H", len(c["leds"]))
    out += b"".join(s(n) + struct.pack("<I", 0) for n in c["leds"])
    out += struct.pack("<H", len(c["colors"])) + b"".join(r.pack_color(x) for x in c["colors"])
    return struct.pack("<I", len(out) + 4) + out


class FakeOpenRGB:
    """Answers the SDK packets PC Monitor uses and records every packet it receives.

    Like OpenRGB 1.1 it applies UPDATEMODE only when the color mode is one the mode's flags
    allow and the speed is inside the mode's speed range, either way round (otherwise it drops
    it without a word), and keeps the LED colors it is sent, so a
    read-back shows what the board took (PCM-READ-011)."""

    def __init__(self, controllers=None, version=4, ignore=()):
        self.controllers = controllers if controllers is not None else [board(), gpu()]
        self.ignore = frozenset(ignore)      # write packets to drop, like a broken board
        self.version = version
        self.packets = []            # (device, packet id, payload)
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.port = self.sock.getsockname()[1]
        self.running = True
        threading.Thread(target=self._accept, daemon=True).start()

    def close(self):
        self.running = False
        try:
            self.sock.close()
        except OSError:
            pass

    def writes(self, wait_for=0, timeout=3.0):
        """Packets that change the lights. The client doesn't wait for an answer to these,
        so wait (up to `timeout`) until at least `wait_for` have arrived."""
        end = time.monotonic() + timeout
        while True:
            got = [p for p in self.packets if p[1] >= r.RESIZEZONE]
            if len(got) >= wait_for or time.monotonic() > end:
                return got
            time.sleep(0.01)

    def _accept(self):
        while self.running:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _exact(self, conn, n):
        buf = b""
        while len(buf) < n:
            chunk = conn.recv(n - len(buf))
            if not chunk:
                raise EOFError
            buf += chunk
        return buf

    def _reply(self, conn, dev, pkt, body):
        conn.sendall(r.HEADER.pack(r.MAGIC, dev, pkt, len(body)) + body)

    def _serve(self, conn):
        version = 0
        with conn:
            try:
                while True:
                    magic, dev, pkt, size = r.HEADER.unpack(self._exact(conn, r.HEADER.size))
                    body = self._exact(conn, size)
                    self.packets.append((dev, pkt, body))
                    if pkt in self.ignore:
                        continue
                    if pkt == r.REQUEST_PROTOCOL_VERSION:
                        version = min(struct.unpack("<I", body)[0], self.version)
                        self._reply(conn, 0, pkt, struct.pack("<I", self.version))
                    elif pkt == r.REQUEST_CONTROLLER_COUNT:
                        # an unasked-for notice first, as OpenRGB can send one at any time
                        self._reply(conn, 0, r.DEVICE_LIST_UPDATED, b"")
                        self._reply(conn, 0, pkt, struct.pack("<I", len(self.controllers)))
                    elif pkt == r.REQUEST_CONTROLLER_DATA:
                        ver = struct.unpack("<I", body)[0] if body else 0
                        self._reply(conn, dev, pkt, pack_controller(self.controllers[dev], ver))
                    elif pkt == r.RESIZEZONE:
                        zone, n = struct.unpack("<ii", body)
                        c = self.controllers[dev]
                        c["zones"][zone]["leds_count"] = n
                        c["leds"] = ["LED %d" % i for i in
                                     range(sum(z["leds_count"] for z in c["zones"]))]
                        c["colors"] = [(0, 0, 0)] * len(c["leds"])
                    elif pkt == r.UPDATEMODE:
                        rd = r.Reader(body)
                        rd.u32()
                        idx = rd.i32()
                        m = r.parse_mode(rd, version)
                        c = self.controllers[dev]
                        lo, hi = sorted((m["speed_min"], m["speed_max"]))
                        if 0 <= idx < len(c["modes"]) and r.color_mode_allowed(
                                c["modes"][idx]["flags"], m["color_mode"]) \
                                and lo <= m["speed"] <= hi:
                            c["modes"][idx] = m
                            c["active_mode"] = idx
                    elif pkt == r.UPDATELEDS:
                        rd = r.Reader(body)
                        rd.u32()
                        colors = rd.colors()
                        c = self.controllers[dev]
                        if len(colors) == len(c["colors"]):
                            c["colors"] = colors
            except (EOFError, OSError):
                return
