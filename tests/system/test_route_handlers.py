"""PCM-ISO-019, the whole family: a route handler still running when its page closes must not
error the test at teardown, and a real error in a handler must still show."""
import pytest
from playwright.sync_api import BrowserContext, Error, Page

from route_guard import closed_safe


@pytest.mark.parametrize("msg", ["APIResponse.text: Response has been disposed",
                                 "Route.fetch: Target page, context or browser has been closed"])
def test_a_handler_cut_off_by_a_closing_page_is_quiet(msg):
    def handler(route):
        raise Error(msg)
    assert closed_safe(handler)(object()) is None


def test_other_handler_errors_still_raise():
    def bad(route):
        raise Error("Route.fulfill: something else went wrong")

    def broken(route):
        raise KeyError("net")
    with pytest.raises(Error, match="something else"):
        closed_safe(bad)(object())
    with pytest.raises(KeyError):
        closed_safe(broken)(object())


def test_every_page_and_context_route_is_wrapped():
    assert hasattr(Page.route, "__wrapped__") and hasattr(BrowserContext.route, "__wrapped__")
