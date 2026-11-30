"""Motherboard RGB lighting through OpenRGB's SDK server (DESIGN.md F24).

OpenRGB 1.1 runs on the PC as a Windows service and listens on 127.0.0.1:6742. This module
is a small client for its SDK protocol: it reads the controllers, and it can change a
controller's mode, colors and the size of a resizable zone.

Safety rules (F24):
- It never sends SAVEMODE (packet 1102). Nothing is written to the board's flash, so a
  reboot or power cut returns the lights to the board's own setting. `send` refuses any
  packet id that is not in ALLOWED_PACKETS.
- Every socket call has a short timeout, so a stuck OpenRGB can't hold up the server.
- Every value from the page is validated here before anything is sent.
"""

import socket
import struct
import threading

HOST = "127.0.0.1"
PORT = 6742
TIMEOUT = 2.0
CLIENT_NAME = "PC Monitor"
# Highest SDK protocol version this client parses. OpenRGB answers with the lower of its
# own version and this one, and then sends controller data in that version's layout.
PROTOCOL_VERSION = 4

MAGIC = b"ORGB"
HEADER = struct.Struct("<4sIII")

REQUEST_CONTROLLER_COUNT = 0
REQUEST_CONTROLLER_DATA = 1
REQUEST_PROTOCOL_VERSION = 40
SET_CLIENT_NAME = 50
DEVICE_LIST_UPDATED = 100
RESIZEZONE = 1000
UPDATELEDS = 1050
UPDATEZONELEDS = 1051
SETCUSTOMMODE = 1100
UPDATEMODE = 1101
SAVEMODE = 1102  # never sent: writes the mode to the board's flash

ALLOWED_PACKETS = frozenset({
    REQUEST_CONTROLLER_COUNT, REQUEST_CONTROLLER_DATA, REQUEST_PROTOCOL_VERSION,
    SET_CLIENT_NAME, RESIZEZONE, UPDATELEDS, UPDATEZONELEDS, SETCUSTOMMODE, UPDATEMODE,
})

# Mode flags (OpenRGB RGBController.h)
MODE_FLAG_HAS_SPEED = 1 << 0
MODE_FLAG_HAS_BRIGHTNESS = 1 << 4
MODE_FLAG_HAS_PER_LED_COLOR = 1 << 5
MODE_FLAG_HAS_MODE_SPECIFIC_COLOR = 1 << 6
MODE_FLAG_HAS_RANDOM_COLOR = 1 << 7
# Color modes
COLOR_MODE_NONE = 0
COLOR_MODE_PER_LED = 1
COLOR_MODE_MODE_SPECIFIC = 2
COLOR_MODE_RANDOM = 3

DEVICE_TYPE_MOTHERBOARD = 0

DEFAULT_BRIGHTNESS = 50
MAX_ZONE_LEDS = 240


class OpenRGBError(Exception):
    """OpenRGB is not reachable or answered with something we can't read."""


# ---------------------------------------------------------------- byte helpers

class Reader:
    def __init__(self, data):
        self.data = bytes(data)
        self.pos = 0

    def take(self, n):
        if n < 0 or self.pos + n > len(self.data):
            raise OpenRGBError("controller data ended early")
        chunk = self.data[self.pos:self.pos + n]
        self.pos += n
        return chunk

    def u16(self):
        return struct.unpack("<H", self.take(2))[0]

    def u32(self):
        return struct.unpack("<I", self.take(4))[0]

    def i32(self):
        return struct.unpack("<i", self.take(4))[0]

    def string(self):
        n = self.u16()
        return self.take(n).split(b"\0", 1)[0].decode("utf-8", "replace")

    def colors(self):
        n = self.u16()
        return [unpack_color(self.u32()) for _ in range(n)]


def pack_string(text):
    raw = text.encode("utf-8") + b"\0"
    return struct.pack("<H", len(raw)) + raw


def pack_color(rgb):
    r, g, b = rgb
    return struct.pack("<BBBB", r, g, b, 0)


def unpack_color(value):
    raw = struct.pack("<I", value)
    return (raw[0], raw[1], raw[2])


def hex_to_rgb(text):
    """'#12abEF' -> (18, 171, 239). Raises ValueError on anything else."""
    if not isinstance(text, str) or len(text) != 7 or text[0] != "#":
        raise ValueError("color must look like #rrggbb")
    try:
        return tuple(int(text[i:i + 2], 16) for i in (1, 3, 5))
    except ValueError:
        raise ValueError("color must look like #rrggbb") from None


def rgb_to_hex(rgb):
    return "#%02x%02x%02x" % tuple(rgb)


def scale(rgb, brightness):
    """Scale a color by brightness 0-100 (used for modes without their own brightness)."""
    return tuple(int(round(c * brightness / 100)) for c in rgb)


# ---------------------------------------------------------------- controller data

def parse_mode(r, version):
    m = {"name": r.string(), "value": r.i32(), "flags": r.u32(),
         "speed_min": r.u32(), "speed_max": r.u32()}
    if version >= 3:
        m["brightness_min"] = r.u32()
        m["brightness_max"] = r.u32()
    m["colors_min"] = r.u32()
    m["colors_max"] = r.u32()
    m["speed"] = r.u32()
    if version >= 3:
        m["brightness"] = r.u32()
    m["direction"] = r.u32()
    m["color_mode"] = r.u32()
    m["colors"] = r.colors()
    return m


def pack_mode(m, version):
    out = pack_string(m["name"]) + struct.pack(
        "<iIII", m["value"], m["flags"], m["speed_min"], m["speed_max"])
    if version >= 3:
        out += struct.pack("<II", m.get("brightness_min", 0), m.get("brightness_max", 0))
    out += struct.pack("<III", m["colors_min"], m["colors_max"], m["speed"])
    if version >= 3:
        out += struct.pack("<I", m.get("brightness", 0))
    out += struct.pack("<II", m["direction"], m["color_mode"])
    out += struct.pack("<H", len(m["colors"])) + b"".join(pack_color(c) for c in m["colors"])
    return out


def parse_controller(data, version):
    r = Reader(data)
    r.u32()  # data size
    c = {"type": r.i32(), "name": r.string()}
    if version >= 1:
        c["vendor"] = r.string()
    c["description"] = r.string()
    c["version"] = r.string()
    c["serial"] = r.string()
    c["location"] = r.string()
    num_modes = r.u16()
    c["active_mode"] = r.i32()
    c["modes"] = [parse_mode(r, version) for _ in range(num_modes)]
    zones = []
    for _ in range(r.u16()):
        z = {"name": r.string(), "type": r.i32(), "leds_min": r.u32(), "leds_max": r.u32(),
             "leds_count": r.u32()}
        matrix_len = r.u16()
        if matrix_len:
            r.take(matrix_len)
        if version >= 4:
            for _ in range(r.u16()):
                r.string()
                r.i32()
                r.u32()
                r.u32()
        zones.append(z)
    c["zones"] = zones
    c["leds"] = []
    for _ in range(r.u16()):
        c["leds"].append(r.string())
        r.u32()
    c["colors"] = r.colors()
    return c


# ---------------------------------------------------------------- client

class Client:
    """One connection to OpenRGB. Not thread safe; RgbService serializes calls."""

    def __init__(self, host=HOST, port=PORT, timeout=TIMEOUT):
        self.host, self.port, self.timeout = host, port, timeout
        self.sock = None
        self.version = 0

    def connect(self):
        try:
            self.sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
        except OSError as exc:
            raise OpenRGBError("OpenRGB is not running (%s)" % exc) from None
        self.sock.settimeout(self.timeout)
        self.send(0, SET_CLIENT_NAME, CLIENT_NAME.encode() + b"\0")
        self.send(0, REQUEST_PROTOCOL_VERSION, struct.pack("<I", PROTOCOL_VERSION))
        server = struct.unpack("<I", self.recv(REQUEST_PROTOCOL_VERSION)[:4])[0]
        self.version = min(server, PROTOCOL_VERSION)
        return self

    def close(self):
        if self.sock is not None:
            try:
                self.sock.close()
            finally:
                self.sock = None

    def send(self, dev, pkt, payload=b""):
        if pkt not in ALLOWED_PACKETS:
            raise OpenRGBError("packet %d is not allowed" % pkt)
        try:
            self.sock.sendall(HEADER.pack(MAGIC, dev, pkt, len(payload)) + payload)
        except OSError as exc:
            self.close()
            raise OpenRGBError("lost OpenRGB (%s)" % exc) from None

    def _exact(self, n):
        buf = b""
        while len(buf) < n:
            try:
                chunk = self.sock.recv(n - len(buf))
            except OSError as exc:
                self.close()
                raise OpenRGBError("lost OpenRGB (%s)" % exc) from None
            if not chunk:
                self.close()
                raise OpenRGBError("OpenRGB closed the connection")
            buf += chunk
        return buf

    def recv(self, want):
        """Read packets until one with id `want` arrives (skips list-updated notices)."""
        for _ in range(16):
            magic, _dev, pkt, size = HEADER.unpack(self._exact(HEADER.size))
            if magic != MAGIC or size > 1 << 22:
                self.close()
                raise OpenRGBError("OpenRGB sent a packet we can't read")
            body = self._exact(size)
            if pkt == want:
                return body
        raise OpenRGBError("no answer from OpenRGB")

    def controller_count(self):
        self.send(0, REQUEST_CONTROLLER_COUNT)
        return struct.unpack("<I", self.recv(REQUEST_CONTROLLER_COUNT)[:4])[0]

    def controller(self, idx):
        self.send(idx, REQUEST_CONTROLLER_DATA, struct.pack("<I", self.version))
        return parse_controller(self.recv(REQUEST_CONTROLLER_DATA), self.version)

    def controllers(self):
        return [self.controller(i) for i in range(self.controller_count())]

    def resize_zone(self, idx, zone, size):
        self.send(idx, RESIZEZONE, struct.pack("<ii", zone, size))

    def update_mode(self, idx, mode_idx, mode):
        body = struct.pack("<i", mode_idx) + pack_mode(mode, self.version)
        self.send(idx, UPDATEMODE, struct.pack("<I", 4 + len(body)) + body)

    def update_leds(self, idx, colors):
        body = struct.pack("<H", len(colors)) + b"".join(pack_color(c) for c in colors)
        self.send(idx, UPDATELEDS, struct.pack("<I", 4 + len(body)) + body)


# ---------------------------------------------------------------- what the page sees

def pick_board(controllers):
    """Index of the motherboard controller, or None."""
    for i, c in enumerate(controllers):
        if c["type"] == DEVICE_TYPE_MOTHERBOARD:
            return i
    return None


def describe(controller):
    """The parts of a controller the page needs."""
    modes = []
    for m in controller["modes"]:
        modes.append({
            "name": m["name"],
            "color": bool(m["flags"] & (MODE_FLAG_HAS_PER_LED_COLOR
                                        | MODE_FLAG_HAS_MODE_SPECIFIC_COLOR)),
            "speed": bool(m["flags"] & MODE_FLAG_HAS_SPEED),
            "brightness": bool(m["flags"] & MODE_FLAG_HAS_BRIGHTNESS),
        })
    zones = [{"name": z["name"], "leds": z["leds_count"],
              "resizable": z["leds_min"] != z["leds_max"],
              "min": z["leds_min"], "max": min(z["leds_max"], MAX_ZONE_LEDS)}
             for z in controller["zones"]]
    active = controller["active_mode"]
    mode_name = controller["modes"][active]["name"] if 0 <= active < len(modes) else None
    return {"name": controller["name"], "modes": modes, "zones": zones, "mode": mode_name}


def validate(body, controller):
    """Check a POST body against the controller. Returns a clean dict or raises ValueError.

    Body: {"mode": str, "color": "#rrggbb", "brightness": 0-100, "speed": 0-100,
           "zone_sizes": {zone name: int}, "off": bool}. Every key is optional; unknown
    keys, wrong types and booleans in number fields are refused (ledger PCM-INPUT-002).
    """
    if not isinstance(body, dict):
        raise ValueError("body must be an object")
    known = {"mode", "color", "brightness", "speed", "zone_sizes", "off"}
    extra = set(body) - known
    if extra:
        raise ValueError("unknown setting: %s" % ", ".join(sorted(extra)))
    out = {}
    if "mode" in body:
        names = [m["name"] for m in controller["modes"]]
        if not isinstance(body["mode"], str) or body["mode"] not in names:
            raise ValueError("unknown mode")
        out["mode"] = body["mode"]
    if "color" in body:
        out["color"] = hex_to_rgb(body["color"])
    for key in ("brightness", "speed"):
        if key in body:
            v = body[key]
            if isinstance(v, bool) or not isinstance(v, int) or not 0 <= v <= 100:
                raise ValueError("%s must be a whole number from 0 to 100" % key)
            out[key] = v
    if "off" in body:
        if not isinstance(body["off"], bool):
            raise ValueError("off must be true or false")
        out["off"] = body["off"]
    if "zone_sizes" in body:
        sizes = body["zone_sizes"]
        if not isinstance(sizes, dict):
            raise ValueError("zone_sizes must be an object")
        zones = {z["name"]: z for z in controller["zones"]}
        out["zone_sizes"] = {}
        for name, n in sizes.items():
            z = zones.get(name)
            if z is None or z["leds_min"] == z["leds_max"]:
                raise ValueError("zone %r can't be resized" % name)
            hi = min(z["leds_max"], MAX_ZONE_LEDS)
            if isinstance(n, bool) or not isinstance(n, int) or not z["leds_min"] <= n <= hi:
                raise ValueError("zone %r size must be %d to %d" % (name, z["leds_min"], hi))
            out["zone_sizes"][name] = n
    return out


def plan(choice, controller):
    """Turn a validated choice into the steps to send: list of (kind, args).

    kind is "resize" (zone index, size), "mode" (mode index, mode dict) or "leds" (colors).
    Brightness goes into the mode's own brightness when it has one, otherwise into the
    colors. Off is Direct (or Static) with every LED black.
    """
    steps = []
    zones = [z["name"] for z in controller["zones"]]
    led_total = sum(z["leds_count"] for z in controller["zones"])
    for name, n in sorted(choice.get("zone_sizes", {}).items()):
        idx = zones.index(name)
        steps.append(("resize", idx, n))
        led_total += n - controller["zones"][idx]["leds_count"]
    modes = controller["modes"]
    names = [m["name"] for m in modes]
    brightness = choice.get("brightness", DEFAULT_BRIGHTNESS)
    color = choice.get("color", (255, 255, 255))
    if choice.get("off"):
        name = next((n for n in ("Direct", "Static") if n in names), None)
        if name is None:
            raise ValueError("this board has no Direct or Static mode to turn off with")
        color, brightness = (0, 0, 0), 0
    else:
        name = choice.get("mode") or names[controller["active_mode"]]
    idx = names.index(name)
    mode = dict(modes[idx])
    mode["colors"] = list(mode["colors"])
    has_brightness = bool(mode["flags"] & MODE_FLAG_HAS_BRIGHTNESS) and "brightness_max" in mode
    if has_brightness:
        lo, hi = mode["brightness_min"], mode["brightness_max"]
        mode["brightness"] = int(round(lo + (hi - lo) * brightness / 100))
        shown = color
    else:
        shown = scale(color, brightness)
    if "speed" in choice and mode["flags"] & MODE_FLAG_HAS_SPEED:
        lo, hi = mode["speed_min"], mode["speed_max"]
        mode["speed"] = int(round(lo + (hi - lo) * choice["speed"] / 100))
    if mode["color_mode"] == COLOR_MODE_MODE_SPECIFIC and mode["colors"]:
        mode["colors"] = [shown] * len(mode["colors"])
    steps.append(("mode", idx, mode))
    if mode["color_mode"] == COLOR_MODE_PER_LED and led_total > 0:
        steps.append(("leds", [shown] * led_total))
    return steps


class RgbService:
    """Server-side owner of the OpenRGB connection. Calls are serialized by a lock."""

    def __init__(self, host=HOST, port=PORT, timeout=TIMEOUT):
        self.host, self.port, self.timeout = host, port, timeout
        self.lock = threading.Lock()

    def _open(self):
        return Client(self.host, self.port, self.timeout).connect()

    def _board(self, client):
        controllers = client.controllers()
        idx = pick_board(controllers)
        if idx is None:
            raise OpenRGBError("OpenRGB is running but found no motherboard lighting")
        return idx, controllers[idx]

    def status(self):
        with self.lock:
            client = None
            try:
                client = self._open()
                _idx, board = self._board(client)
                return {"available": True, "error": None, **describe(board)}
            except OpenRGBError as exc:
                return {"available": False, "error": str(exc)}
            finally:
                if client:
                    client.close()

    def apply(self, body):
        """Validate and apply. Raises ValueError (bad input) or OpenRGBError."""
        with self.lock:
            client = self._open()
            try:
                idx, board = self._board(client)
                choice = validate(body, board)
                for step in plan(choice, board):
                    if step[0] == "resize":
                        client.resize_zone(idx, step[1], step[2])
                    elif step[0] == "mode":
                        client.update_mode(idx, step[1], step[2])
                    else:
                        client.update_leds(idx, step[1])
                return choice
            finally:
                client.close()
