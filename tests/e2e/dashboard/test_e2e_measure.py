"""Measure rig: a config measured from the Rigs page with no experiment, its
prompts answered in the card, the report, the history and Apply gamma; and
measure mode from an experiment's Session setup."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from dashboard_e2e import Dashboard, Page, read_yaml, wait_for


@pytest.fixture
def rig(dashboard: Dashboard) -> Any:
    made = dashboard.add_rig("alhazen/mac", "measured")
    yield made
    if measurements(dashboard, made)["measuring"]:
        dashboard.post("/api/machine-rigs/measure/stop", {})
    wait_for(lambda: not measurements(dashboard, made)["measuring"], "the measurement to end", 90)
    dashboard.post("/api/machine-rigs/delete", {"id": made["id"]})


def measurements(dashboard: Dashboard, rig: Any) -> dict[str, Any]:
    return dashboard.get(f"/api/machine-rigs/measurements?id={rig['id']}")


def card(page: Page, title: str) -> Any:
    return page.dialog().locator(f".meas5[data-key='{title}']")


def open_measure(page: Page, rig: Any, answers: str = "dashboard") -> None:
    page.open("#/settings/rigs")
    page.page.click(f"main [data-act=open][data-name=measure][data-arg='{rig['name']}']")
    page.page.wait_for_selector("#u5dialog[open] .mhead")
    page.settle()
    page.dialog().locator("select").first.select_option(answers)
    page.dialog().locator("label:has-text('In a window') input").check()


def run(page: Page, title: str) -> tuple[Any, str]:
    box = card(page, title)
    before = box.inner_text()
    box.locator("button:text-is('Run')").click()
    return box, before


def state(page: Page, title: str, before: str, timeout: float = 120) -> str:
    """The card's words once its run has ended and said something new."""
    box = card(page, title)

    def ended() -> str | None:
        idle = box.locator("button:text-is('Run')")
        if not idle.count() or idle.is_disabled():
            return None
        words = box.inner_text()
        return words if words != before else None

    try:
        return wait_for(ended, f"{title} to end", timeout, 0.5)
    except AssertionError as error:
        raise AssertionError(f"{error}: {box.inner_text()}") from None


def test_refresh_is_measured_reported_and_kept(page: Page, dashboard: Dashboard, rig: Any) -> None:
    open_measure(page, rig)
    _, before = run(page, "monitor.refresh")
    words = state(page, "monitor.refresh", before)
    assert "Hz measured against 60 configured" in words, words
    assert "from the Rigs page" in words

    kept = measurements(dashboard, rig)
    entry = kept["history"][0]
    store = Path(rig["file"]).parent / "measurements"
    assert (store / "index.json").is_file()
    assert (store / f"{entry['id']}.json").is_file()

    card(page, "monitor.refresh").locator("button:text-is('Report')").click()
    page.settle(800)
    assert "Frames timed" in page.dialog_text(), page.dialog_text()

    def check() -> None:
        open_measure(page, rig)
        assert "Hz measured against 60 configured" in card(page, "monitor.refresh").inner_text()

    page.reload()
    check()
    dashboard.restart()
    page.open()
    check()
    assert page.errors == [] and page.failed == []


def test_a_question_is_answered_in_the_card_and_the_rig_file_is_left(
    page: Page, dashboard: Dashboard, rig: Any
) -> None:
    file = Path(rig["file"]).read_bytes()
    open_measure(page, rig)
    box, before = run(page, "monitor.geometry")
    ask = box.locator(".mx-ask")
    ask.wait_for(timeout=90000)
    assert "answer needed" in box.inner_text().lower()

    ask.locator("button:text-is('Send')").click()
    assert "Type the value first." in ask.inner_text()

    entry = ask.locator("input")
    entry.fill("57")
    entry.press("Enter")
    # The ruler bar is checked on the rig's own screen, so its key stays at the rig.
    wait_for(lambda: "At the rig: hold a tape" in box.inner_text(), "the step at the rig", 60)
    box.locator("button:text-is('Stop')").click()
    words = state(page, "monitor.geometry", before)
    assert "A later attempt: cancelled" in words, words
    assert Path(rig["file"]).read_bytes() == file
    assert page.errors == [] and page.failed == []


def test_stop_this_measurement_cancels_it(page: Page, dashboard: Dashboard, rig: Any) -> None:
    open_measure(page, rig)
    box, before = run(page, "monitor.geometry")
    ask = box.locator(".mx-ask")
    ask.wait_for(timeout=90000)
    ask.locator("button:text-is('Stop this measurement')").click()
    words = state(page, "monitor.geometry", before)
    assert "A later attempt: cancelled, stopped on the dashboard" in words, words
    assert "1970" not in words
    assert page.errors == [] and page.failed == []


def test_a_run_is_stopped_from_the_card_and_leaves_no_process(
    page: Page, dashboard: Dashboard, rig: Any
) -> None:
    open_measure(page, rig, "rig")
    box, before = run(page, "monitor.geometry")
    stop = box.locator("button:text-is('Stop')")
    stop.wait_for(timeout=90000)
    stop.click()
    wait_for(lambda: not measurements(dashboard, rig)["measuring"], "the run to stop", 60)
    wait_for(lambda: len(dashboard.tree()) <= 2, "its processes to end", 30)
    assert page.errors == []


def test_what_this_machine_lacks_is_unavailable_with_the_reason(
    page: Page, dashboard: Dashboard, rig: Any
) -> None:
    open_measure(page, rig)
    for title, reason in (
        ("monitor.colour", "colorimeter"),
        ("reward.connection", ""),
        ("neural.stream", ""),
        ("tracker.calibration", ""),
    ):
        if title == "tracker.calibration":
            run(page, title)
            page.settle(500)
            assert "give a subject ID first" in page.dialog_text()
            page.dialog().locator("input[placeholder^='For measurements of a subject']").fill("s01")
        _, before = run(page, title)
        words = state(page, title, before)
        assert "A later attempt: unavailable" in words, words
        assert reason in words and "1970" not in words
    assert page.errors == [] and page.failed == []


def test_luminance_readings_are_fitted_and_apply_gamma_writes_the_file(
    page: Page, dashboard: Dashboard, rig: Any, tmp_path: Path
) -> None:
    readings = tmp_path / "lectures \u00e9cran.csv"
    levels = [0, 32, 64, 96, 128, 160, 192, 224, 255]
    readings.write_text(
        "level,luminance\n" + "".join(f"{v},{0.3 + 100 * (v / 255) ** 2.2:.3f}\n" for v in levels),
        encoding="utf-8",
    )
    open_measure(page, rig)
    box = card(page, "monitor.luminance")
    box.locator("input[name^='mi-monitor.luminance.rea']").fill(str(readings))
    _, before = run(page, "monitor.luminance")
    words = state(page, "monitor.luminance", before)
    assert "MEASURED" in words.upper() and "2.2" in words, words

    box.locator("button:text-is('Apply gamma')").click()
    gamma = Path(rig["file"]).with_name(Path(rig["file"]).stem + "_gamma.yaml")
    wait_for(gamma.is_file, "the gamma file", 30)
    assert (
        abs(float(str(read_yaml(gamma)).split("gamma")[1].split(":")[1].split(",")[0]) - 2.2) < 0.1
    )
    page.settle()
    assert "Apply gamma again" in card(page, "monitor.luminance").inner_text()
    assert page.errors == [] and page.failed == []
