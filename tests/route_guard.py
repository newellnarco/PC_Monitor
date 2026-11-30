"""Route handler guard for every browser test (installed by tests/conftest.py).

Route handlers (page.route / context.route) that fetch the real answer and rewrite it can still
be running when a test ends and its page closes; Playwright then raises "Response has been
disposed" or "Target page, context or browser has been closed" from the handler, and the test
errors at teardown although it passed (PCM-ISO-019). Every handler is wrapped so that only that
error, which means the request no longer matters, is dropped; any other error still raises."""
import functools
import re

from playwright.sync_api import BrowserContext, Error, Page

CLOSED = re.compile(r"has been disposed|has been closed|Target closed", re.I)


def closed_safe(handler):
    if getattr(handler, "_closed_safe", False):
        return handler

    @functools.wraps(handler)      # Playwright passes (route) or (route, request) by the handler's signature
    def run(*args, **kw):
        try:
            return handler(*args, **kw)
        except Error as e:
            if CLOSED.search(str(e)):
                return None             # the page or context closed while this request ran
            raise
    run._closed_safe = True
    return run


def _wrap(cls):
    original = cls.route

    def route(self, url, handler, *args, **kw):
        return original(self, url, closed_safe(handler), *args, **kw)
    route.__wrapped__ = original
    cls.route = route


def install():
    """Called once by tests/conftest.py; importing this module alone changes nothing."""
    for cls in (Page, BrowserContext):
        if not hasattr(cls.route, "__wrapped__"):
            _wrap(cls)
