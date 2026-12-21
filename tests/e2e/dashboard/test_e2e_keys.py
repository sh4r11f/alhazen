"""The keys the page answers besides Tab, Enter and Escape: a menu is opened,
walked and chosen from without the mouse."""

from __future__ import annotations

from dashboard_e2e import Dashboard, Page, wait_for

MODE = "main select[name=mode]"


def open_setup(page: Page, dashboard: Dashboard, name: str, mode: str) -> None:
    pid = dashboard.project(name)["id"]
    page.open(f"#/setup?project={pid}&mode={mode}")
    page.page.wait_for_selector("main [data-act=r4-start]")


def test_a_menu_is_opened_walked_and_chosen_from_by_keyboard(
    page: Page, dashboard: Dashboard
) -> None:
    open_setup(page, dashboard, "audit_scaffold", "simulate")
    keys = page.page.keyboard
    offered = page.page.evaluate(
        f"[...document.querySelectorAll('{MODE} option')]"
        ".filter(o => !o.disabled).map(o => o.value)"
    )

    def menu_open() -> bool:
        return page.page.locator("[role=listbox]:visible").count() > 0

    button = page.page.locator("main .lb5-btn[data-name=mode]").first
    button.focus()
    keys.press("ArrowDown")
    wait_for(menu_open, "the menu to open on Arrow Down")
    # Escape closes it and chooses nothing.
    keys.press("End")
    keys.press("Escape")
    wait_for(lambda: not menu_open(), "the menu to close on Escape")
    assert page.page.input_value(MODE) == "simulate"
    # End and Enter take the last entry; Home and Space the first.
    page.page.locator("main .lb5-btn[data-name=mode]").first.focus()
    keys.press("ArrowUp")
    wait_for(menu_open, "the menu to open on Arrow Up")
    keys.press("End")
    keys.press("Enter")
    wait_for(lambda: page.page.input_value(MODE) == offered[-1], "End and Enter to choose")
    assert not menu_open()
    page.page.locator("main .lb5-btn[data-name=mode]").first.focus()
    keys.press("ArrowDown")
    wait_for(menu_open, "the menu to open again")
    keys.press("Home")
    keys.press("ArrowDown")
    keys.press("ArrowUp")
    keys.press(" ")
    wait_for(lambda: page.page.input_value(MODE) == offered[0], "Home and Space to choose")
    # A letter goes to the entry that starts with it.
    page.page.locator("main .lb5-btn[data-name=mode]").first.focus()
    keys.press("ArrowDown")
    wait_for(menu_open, "the menu to open a third time")
    keys.press("s")
    keys.press("Enter")
    wait_for(lambda: page.page.input_value(MODE) == "simulate", "a letter to find Simulate")
    assert page.errors == [], page.errors
