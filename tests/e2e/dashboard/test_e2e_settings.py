"""Ask AI with no key, the Account page with no library, and Shut down: refused
while a session runs, and leaving no process behind once it is taken."""

from __future__ import annotations

import pytest
from dashboard_e2e import Dashboard, Page, Refused, wait_for
from test_e2e_sessions import launch, no_children, put, running, setup, switch


def test_ask_ai_without_a_key_says_so_and_takes_no_question(page: Page) -> None:
    page.open("#/overview")
    page.page.click("header [data-act=open][data-name=ai]")
    said = page.dialog_text()
    assert "Ask AI is not available." in said
    reason = said.split("Ask AI is not available.", 1)[1].strip().splitlines()[0]
    assert len(reason) > 20 and "Traceback" not in reason, reason
    assert page.dialog().locator("[name=ai-q]").is_disabled()
    assert page.dialog().locator("[data-act=ai-ask]").is_disabled()
    page.close_dialog()
    assert not page.dialog_open() and page.errors == [], page.errors


def test_the_account_page_without_a_library_says_so(page: Page) -> None:
    page.open("#/settings/account")
    page.wait_text("Connect a library", "main")
    before = " ".join(page.text().split())
    assert "library" in before.lower() and "undefined" not in before
    page.page.click("main [data-do=account-refresh]")
    page.settle(1000)
    assert " ".join(page.text().split()) == before
    assert page.errors == [], page.errors


def test_shut_down_waits_for_a_session_then_leaves_nothing(
    page: Page, dashboard: Dashboard
) -> None:
    setup(page, dashboard, "simulate")
    put(page, "usubject", "s09")
    put(page, "trials", "400")
    switch(page, "headless", True)
    run = launch(page, dashboard)
    running(dashboard, run["id"], "running audit-scaffold")
    try:
        page.page.click("header [data-act=open][data-name=shutdown]")
        assert "shutting down never ends a session" in page.dialog_text()
        assert page.dialog().locator("[data-do=shutdown]").count() == 0
        page.close_dialog()
        # The route refuses too, so nothing else can end a session this way.
        with pytest.raises(Refused):
            dashboard.post("/api/shutdown", {})
        assert dashboard.get(f"/api/runs/{run['id']}")["status"] == "running"
    finally:
        dashboard.post("/api/stop", {"id": run["id"]})
    dashboard.wait_run(run["id"], 60)
    no_children(dashboard)
    dashboard.tree()
    process = dashboard.process
    assert process is not None
    try:
        page.reload()
        page.page.click("header [data-act=open][data-name=shutdown]")
        assert "Shut down the dashboard?" in page.dialog_text()
        page.close_dialog()
        assert process.poll() is None
        page.page.click("header [data-act=open][data-name=shutdown]")
        page.page.click("#u5dialog [data-do=shutdown]")
        page.wait_text("The dashboard has shut down. You can close this tab.", "#app")
        process.wait(timeout=30)
        wait_for(lambda: not dashboard.survivors(), "every process of the dashboard to end", 20)
        assert not (dashboard.state / "server.json").exists()
    finally:
        dashboard.process = None if process.poll() is not None else process
        if dashboard.process is None:
            dashboard.start()
