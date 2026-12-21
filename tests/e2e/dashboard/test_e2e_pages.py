"""Every page draws, at a wide and a narrow window, with nothing failing behind it."""

from __future__ import annotations

import pytest
from dashboard_e2e import Dashboard, Page

GLOBAL = [
    "#/overview",
    "#/settings/experiments",
    "#/settings/rigs",
    "#/settings/servers",
    "#/settings/account",
]
OF_EXPERIMENT = ["#/setup", "#/live", "#/monitor", "#/sessions", "#/results", "#/general", "#/data"]
SIZES = {"wide": (1920, 1080), "narrow": (390, 800)}


def assert_clean(page: Page) -> None:
    assert page.errors == []
    assert page.failed == []
    assert page.page.evaluate("window.Safe.failures.length") == 0


@pytest.mark.parametrize("size", SIZES)
def test_every_page_draws(browser: object, dashboard: Dashboard, size: str) -> None:
    project = dashboard.project("audit_scaffold")["id"]
    page = Page(browser, dashboard, *SIZES[size])
    try:
        for route in GLOBAL + [f"{r}?project={project}" for r in OF_EXPERIMENT]:
            page.go(route)
            assert page.page.locator("main h1, main h2").count() > 0, route
            assert "undefined" not in page.text(), route
            assert "[object Object]" not in page.text(), route
            # Nothing is wider than the window: a narrow window scrolls down, not sideways.
            wider = page.page.evaluate(
                "document.documentElement.scrollWidth - document.documentElement.clientWidth"
            )
            assert wider <= 1, f"{route} is {wider} px wider than a {size} window"
        assert_clean(page)
    finally:
        page.close()


def test_an_address_nobody_wrote_goes_somewhere(page: Page, dashboard: Dashboard) -> None:
    page.go("#/no-such-page")
    assert page.page.locator("main h1").count() == 1
    page.go("#/sessions/no-such-session")
    assert "No such session" in page.text()
    assert_clean(page)


def test_the_theme_is_kept(page: Page) -> None:
    for theme in ("dark", "light"):
        page.page.click("[data-menu=settings]")
        page.page.click(f"[data-act='r4-theme'][data-arg='{theme}']")
        page.page.keyboard.press("Escape")
        assert page.page.evaluate("document.documentElement.dataset.theme") == theme
        page.reload()
        assert page.page.evaluate("document.documentElement.dataset.theme") == theme


def test_a_request_without_the_token_is_refused(dashboard: Dashboard) -> None:
    import urllib.error
    import urllib.request

    with pytest.raises(urllib.error.HTTPError) as refused:
        urllib.request.urlopen(dashboard.origin + "/api/state", timeout=10)
    assert refused.value.code == 403


def test_the_sidebar_is_reached_by_keyboard(page: Page) -> None:
    page.page.keyboard.press("Tab")
    first = page.page.evaluate("document.activeElement.textContent")
    assert "Skip" in first, first
    page.page.keyboard.press("Enter")
    assert page.page.evaluate("document.activeElement.id") == "main"
