"""The live monitor of a session on the real display: the dashboard's own copy
of the page, every channel it asks for, and its buttons reaching the session."""

from __future__ import annotations

import re

from dashboard_e2e import Dashboard, Page, wait_for
from test_e2e_sessions import launch, put, setup, switch


def test_the_live_monitor_shows_a_windowed_session_and_its_buttons_reach_it(
    page: Page, dashboard: Dashboard
) -> None:
    pid = setup(page, dashboard, "test")
    put(page, "usubject", "u01")
    put(page, "uinitials", "AB")
    switch(page, "windowed", True)
    rid = launch(page, dashboard)["id"]
    wait_for(lambda: dashboard.get(f"/api/runs/{rid}").get("monitor"), "the monitor", 90)
    asked: set[tuple[str, str, int]] = set()

    def note(response: object) -> None:
        if "/monitor" in response.url:  # type: ignore[attr-defined]
            name = response.url.split("?")[0].rsplit("/", 1)[-1]  # type: ignore[attr-defined]
            asked.add((response.request.method, name, response.status))  # type: ignore[attr-defined]

    page.page.context.on("response", note)
    # The page holds a request open while nothing changes, so the network never idles.
    page.page.goto(f"{dashboard.origin}/#/monitor?project={pid}")

    def got(method: str, name: str, status: int) -> bool:
        page.page.wait_for_timeout(100)  # lets the browser's events arrive
        return (method, name, status) in asked

    def framed() -> object:
        page.page.wait_for_timeout(100)
        return next((f for f in page.page.frames if "monitor-page" in f.url), None)

    frame = wait_for(framed, "the monitor's frame", 30)
    frame.wait_for_selector("button[data-command=resume]:visible")
    wait_for(
        lambda: "Resume starts, Quit cancels" in frame.locator("body").inner_text(),
        "the session waiting at its instructions",
        30,
    )
    for channel in ("state", "streams"):
        wait_for(lambda c=channel: got("GET", c, 200), f"the {channel} channel", 30)

    # In a narrow window the plots that do not fit the bar are under More.
    page.page.set_viewport_size({"width": 390, "height": 800})
    page.page.wait_for_selector("main [data-monbar] .more-tabs5:visible")
    page.page.click("main [data-monbar] .more-tabs5")
    under = page.page.locator("#menu-more-panels [data-act=d5-tab]").first
    tab = under.get_attribute("data-arg")
    under.click()
    wait_for(
        lambda: page.page.get_attribute(f"[id='{tab}']", "aria-selected") == "true",
        "the plot under More to be chosen",
    )
    assert page.page.locator(f"[id='{tab}']").is_visible()
    page.page.set_viewport_size({"width": 1400, "height": 900})
    page.page.locator("main [data-monbar] [role=tab]").first.click()
    frame.wait_for_selector("button[data-command=resume]:visible")
    frame.locator("button[data-command=resume]:visible").first.click()
    wait_for(lambda: got("POST", "command", 202), "Resume to reach the session", 20)
    wait_for(lambda: re.search(r"Trial \d+", frame.locator("body").inner_text()), "a trial", 60)
    frame.locator("#stream-gaze_traces").click()
    wait_for(lambda: got("POST", "stream", 200), "a stream to be switched", 20)
    frame.locator("button[data-command=pause]:visible").first.click()
    frame.locator("#routine-auto").click()
    wait_for(lambda: got("POST", "tracker", 202), "the routine to be chosen", 20)

    quit_ = frame.locator("button[data-command=quit]:visible").first
    wait_for(lambda: quit_.get_attribute("aria-disabled") != "true", "Quit to be offered", 20)
    quit_.click()  # asks once
    assert dashboard.get(f"/api/runs/{rid}")["status"] == "running"
    frame.locator("button[data-confirm=quit]:visible").first.click()
    ended = dashboard.wait_run(rid, 60)
    # A session its operator ended is one that ran to its end, not a failed launch.
    assert ended["status"] == "completed", ended["status"]
    # An ended run's monitor answers 204, never an error the browser would log.
    page.page.wait_for_timeout(3000)
    assert not [a for a in asked if a[2] >= 400], sorted(asked)
    assert page.errors == [] and page.failed == [], (page.errors, page.failed)
