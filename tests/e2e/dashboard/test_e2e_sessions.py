"""Session setup: every mode the Mode knob offers is launched from the page,
ends or is stopped, and leaves the files a session writes. Real data on a
development rig is refused before anything starts."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import pytest
from dashboard_e2e import Dashboard, Page, read_yaml, wait_for

MODES = ["run", "test", "simulate", "demo", "movie", "measure"]


@pytest.fixture(autouse=True)
def nothing_left_running(dashboard: Dashboard) -> Any:
    yield
    for run in dashboard.runs():
        if run["status"] in ("running", "starting"):
            dashboard.post("/api/stop", {"id": run["id"]})
            dashboard.wait_run(run["id"], 60)


def setup(page: Page, dashboard: Dashboard, mode: str, name: str = "audit_scaffold") -> str:
    pid = dashboard.project(name)["id"]
    page.open(f"#/setup?project={pid}&mode={mode}")
    page.page.wait_for_selector("main [data-act=r4-start]")
    page.page.evaluate(
        "document.querySelectorAll('#launch-form details').forEach(d => { d.open = true })"
    )
    return pid


def put(page: Page, name: str, value: str) -> None:
    box = page.page.locator(f"main [name={name}]").first
    box.fill(value)
    box.dispatch_event("change")
    page.settle(200)


def switch(page: Page, name: str, on: bool) -> None:
    box = page.page.locator(f"main input[name={name}]")
    if box.is_checked() != on:
        box.click()
    page.settle(200)
    assert page.page.locator(f"main input[name={name}]").is_checked() == on


def shown(page: Page) -> list[str]:
    return page.page.evaluate(
        "[...document.querySelectorAll('main [name]')].filter(e => e.offsetParent).map(e => e.name)"
    )


def launch(page: Page, dashboard: Dashboard) -> dict[str, Any]:
    before = {r["id"] for r in dashboard.runs()}
    button = page.page.locator("main [data-act=r4-start]").first
    assert not button.is_disabled(), page.text("#launch-note")
    button.click()

    def started() -> dict[str, Any] | None:
        new = [r for r in dashboard.runs() if r["id"] not in before]
        return new[0] if new else None

    return wait_for(started, "the run to start", 30)


def stop(page: Page, dashboard: Dashboard, run_id: str) -> tuple[dict[str, Any], float]:
    """Stop run asks once; Keep running leaves it, Yes ends it."""
    page.page.click("[data-act=r4-stop]")
    page.page.wait_for_selector("[data-act=r4-stop-no]")
    assert page.page.evaluate("document.activeElement.getAttribute('data-act')") == "r4-stop-no"
    page.page.click("[data-act=r4-stop-no]")
    page.page.wait_for_selector("[data-act=r4-stop]")
    assert dashboard.get(f"/api/runs/{run_id}")["status"] == "running"
    page.page.click("[data-act=r4-stop]")
    began = time.monotonic()
    page.page.click("[data-act=r4-stop-yes]")
    ended = dashboard.wait_run(run_id, 60)
    return ended, time.monotonic() - began


def no_children(dashboard: Dashboard) -> None:
    def gone() -> bool:
        return len(dashboard.tree()) <= 2  # the launcher and its interpreter

    wait_for(gone, "the session's processes to end", 20)


def option(command: list[str], flag: str) -> str | None:
    return command[command.index(flag) + 1] if flag in command else None


def test_the_mode_knob_offers_every_mode(page: Page, dashboard: Dashboard) -> None:
    setup(page, dashboard, "simulate")
    offered = page.page.evaluate(
        "[...document.querySelectorAll('main select[name=mode] option')].map(o => o.value)"
    )
    assert [m for m in MODES if m in offered] == MODES, offered
    fields = {}
    for mode in MODES:
        setup(page, dashboard, mode)
        fields[mode] = shown(page)
    # Each mode shows the options it reads, and no others.
    assert "trials" in fields["simulate"] and "trials" in fields["test"]
    assert "trials" not in fields["demo"] and "trials" not in fields["run"]
    assert "headless" in fields["simulate"] and "headless" not in fields["test"]
    assert "mouseGaze" in fields["test"] and "mouseGaze" not in fields["simulate"]
    assert {"scale", "columns", "sheet", "clips"} <= set(fields["movie"])
    assert "seed" not in fields["measure"] and "mx-monitor.refresh" in fields["measure"]
    assert "usubject" not in fields["demo"] and "usubject" in fields["run"]
    assert page.errors == [], page.errors


def fitted(dashboard: Dashboard, name: str, **values: Any) -> str:
    """A rig config whose monitor is this machine's own screen where the system
    tells its drawing size (one monitor on Windows): a fullscreen launch on any
    other is refused for the size before anything else is said."""
    if not any(rig["name"] == name for rig in dashboard.rigs()):
        made = dashboard.add_rig("alhazen/mac", name)
        new = made["values"]
        new.update(values)
        surface = (made.get("display") or {}).get("surface")
        if surface:
            new["monitor"]["width_px"], new["monitor"]["height_px"] = surface
        dashboard.post(
            "/api/machine-rigs/save",
            {"id": made["id"], "values": new, "sha256": made["sha256"]},
        )
    return name


def test_real_data_is_refused_on_a_development_rig(page: Page, dashboard: Dashboard) -> None:
    assert not dashboard.rig(fitted(dashboard, "bench-fits"))["values"].get("real_data")
    setup(page, dashboard, "run")
    choose_rig(page, "bench-fits")
    put(page, "usubject", "s01")
    put(page, "uinitials", "\u00c9K")
    button = page.page.locator("main [data-act=r4-start]").first
    assert button.is_disabled()
    note = page.text("#launch-note")
    assert "Cannot start." in note
    assert "run mode records real data" in note and "`real_data: false`" in note
    assert "use Test or Simulate" in note and "Settings, Rigs" in note
    before = len(dashboard.runs())
    # The server refuses it too, whatever the page allows.
    pid = dashboard.project("audit_scaffold")["id"]
    said = page.api("/api/runs", {"project": pid, "mode": "run", "subject": "s01", "session": 1})
    assert "__error" in said and "real_data: false" in said["__error"], said
    assert len(dashboard.runs()) == before
    page.failed.clear()
    # Simulate first is offered beside it and launches the same choices simulated.
    assert not page.page.locator("main [data-act=r4-simfirst]").first.is_disabled()


def test_simulate_runs_to_the_end_and_writes_the_session(
    page: Page, dashboard: Dashboard, experiment: Path
) -> None:
    setup(page, dashboard, "simulate")
    put(page, "usubject", "s01")
    put(page, "uinitials", "\u00c9K")
    put(page, "sessionNo", "3")
    put(page, "seed", "4242")
    put(page, "trials", "2")
    switch(page, "headless", True)
    run = launch(page, dashboard)
    done = dashboard.wait_run(run["id"])
    assert done["status"] == "completed" and done["returncode"] == 0, done["log"][-1500:]
    command = done["command"]
    assert option(command, "--mode") == "simulate" and "--headless" in command
    assert option(command, "--seed") == "4242" and option(command, "--ses") == "3"
    assert option(command, "--sub") == "s01" and option(command, "--initials") == "\u00c9K"
    assert option(command, "--trials-per-condition") == "2"
    assert "seed: 4242 (as given with --seed)" in done["log"]
    # Rehearsal data, never the rig's own root.
    folder = next((experiment / "data-rehearsal").rglob("sub-s01/ses-003/run-01_*"))
    assert not list((experiment / "data").rglob("sub-s01"))
    for name in ("params.yaml", "rig.yaml", "session.json", "session.log", "manifest.yaml"):
        assert (folder / name).stat().st_size > 0, name
    trials = next(folder.glob("*_trials.csv")).read_text(encoding="utf-8").splitlines()
    assert len(trials) > 1
    session = json.loads((folder / "session.json").read_text(encoding="utf-8"))
    assert "4242" in json.dumps(session) and "\u00c9K" in json.dumps(session, ensure_ascii=False)
    # params.yaml is the file as chosen; the snapshot is what ran.
    assert read_yaml(folder / "params.yaml")["paradigm"]["n_per_condition"] == 10
    assert "n_per_condition: 2" in (folder / "config_snapshot.yaml").read_text(encoding="utf-8")
    assert read_yaml(folder / "rig.yaml")["monitor"]["width_px"] == 3024
    # The page says so, and still does after a reload and a restart.
    page.wait_text("Completed", "main")
    no_children(dashboard)
    pid = dashboard.project("audit_scaffold")["id"]
    for again in (page.reload, None):
        if again is None:
            page.forget()
            dashboard.restart()
            page.open()
        else:
            again()
        page.go(f"#/sessions?project={pid}")
        page.wait_text("ses 3", "main")
    assert page.errors == [], page.errors


def test_a_long_simulation_is_stopped_from_the_page(page: Page, dashboard: Dashboard) -> None:
    setup(page, dashboard, "simulate")
    put(page, "usubject", "s02")
    put(page, "trials", "400")
    switch(page, "headless", True)
    run = launch(page, dashboard)
    wait_for(
        lambda: "running audit-scaffold" in dashboard.get(f"/api/runs/{run['id']}")["log"],
        "the session to begin",
        60,
    )
    ended, took = stop(page, dashboard, run["id"])
    assert ended["status"] == "cancelled", ended["status"]
    assert took < 15, f"Stop took {took:.1f} s"
    no_children(dashboard)
    page.wait_text("Stopped", "main")
    assert page.errors == [], page.errors


def test_a_refused_launch_says_why_and_keeps_the_form(page: Page, dashboard: Dashboard) -> None:
    """A test session full-screen on a screen that is not the rig's: the
    experiment refuses, and the page carries the reason back to the form. Where
    the system tells the screen's size, the page says the same before the launch."""
    setup(page, dashboard, "test")
    put(page, "usubject", "s03")
    put(page, "uinitials", "AB")
    switch(page, "windowed", False)
    if (dashboard.rig("mac").get("display") or {}).get("problem"):
        note = page.text("#launch-note")
        assert "Cannot start." in note
        assert "rig config says the monitor is 3024x1964" in note
        assert page.page.locator("main [data-act=r4-start]").first.is_disabled()
        assert page.page.locator("#launch-note [data-name=r4-rig]").count() == 1
        assert page.page.locator("main [name=usubject]").input_value() == "s03"
        return
    run = launch(page, dashboard)
    ended = dashboard.wait_run(run["id"])
    assert ended["status"] == "failed"
    assert ended["failure"]["kind"] == "refused", ended["failure"]
    assert "rig config says the monitor is 3024x1964" in ended["failure"]["reason"]
    page.wait_text("The last launch was refused", "#launch-note")
    assert page.page.locator("main [name=usubject]").input_value() == "s03"
    no_children(dashboard)


def running(dashboard: Dashboard, run_id: str, line: str, timeout: float = 120) -> dict[str, Any]:
    def there() -> bool:
        now = dashboard.get(f"/api/runs/{run_id}")
        return line in now["log"] or now["status"] != "running"

    wait_for(there, f"'{line}' in the run's output", timeout)
    now = dashboard.get(f"/api/runs/{run_id}")
    assert now["status"] == "running", now["log"][-1500:]
    return now


def test_a_windowed_test_session_opens_and_stops(page: Page, dashboard: Dashboard) -> None:
    setup(page, dashboard, "test")
    put(page, "usubject", "s04")
    put(page, "uinitials", "AB")
    switch(page, "windowed", True)
    switch(page, "mouseGaze", True)
    run = launch(page, dashboard)
    now = running(dashboard, run["id"], "running audit-scaffold")
    assert "--windowed" in now["command"] and "--mouse" in now["command"]
    ended, took = stop(page, dashboard, run["id"])
    assert ended["status"] == "cancelled" and took < 15, (ended["status"], took)
    no_children(dashboard)


def test_demo_shows_the_displays_until_stopped(page: Page, dashboard: Dashboard) -> None:
    setup(page, dashboard, "demo")
    switch(page, "windowed", True)
    run = launch(page, dashboard)
    now = running(dashboard, run["id"], "showing:")
    assert option(now["command"], "--mode") == "demo" and "--sub" not in now["command"]
    ended, took = stop(page, dashboard, run["id"])
    assert ended["status"] == "cancelled" and took < 15, (ended["status"], took)
    no_children(dashboard)


def test_movie_renders_a_clip(page: Page, dashboard: Dashboard) -> None:
    pid = setup(page, dashboard, "movie")
    offered = page.page.evaluate(
        "[...document.querySelectorAll('main select[name=scale] option')].map(o => o.value)"
    )
    assert "0.25" in offered, offered
    page.page.click("main .lb5-btn[data-name=scale]")
    page.page.locator("[role=option]", has_text="¼ resolution").first.click()
    page.settle(200)
    run = launch(page, dashboard)
    done = dashboard.wait_run(run["id"])
    assert done["status"] == "completed", done["log"][-1500:]
    assert option(done["command"], "--scale") == "0.25"
    clips = [a for a in done["artifacts"] if a["type"] == "video/mp4"]
    assert clips and clips[0]["size"] > 0
    assert (Path(done["directory"]) / "media" / clips[0]["path"]).stat().st_size == clips[0]["size"]
    # The page says the launch is over and its record plays the clip.
    page.wait_text("Completed", "main [aria-label='Run output']")
    page.open(f"#/sessions/{run['id'][:8]}?project={pid}")
    page.wait_text(clips[0]["path"], "main")
    assert page.page.locator("main video").count() >= 1
    assert page.errors == [], page.errors


@pytest.mark.parametrize("bad", ["-1", "1.5"])
def test_a_bad_seed_is_refused_at_the_field(page: Page, dashboard: Dashboard, bad: str) -> None:
    setup(page, dashboard, "simulate")
    put(page, "usubject", "s05")
    put(page, "seed", bad)
    before = len(dashboard.runs())
    button = page.page.locator("main [data-act=r4-start]").first
    if not button.is_disabled():
        button.click()
        page.settle(800)
    assert len(dashboard.runs()) == before, "a session started with a seed that is no seed"


def test_start_pressed_straight_after_typing_starts_the_run(
    page: Page, dashboard: Dashboard
) -> None:
    """The seed's change, sent as the field loses focus on the press, redraws
    the launch bar under the pointer; the press must still start the run."""
    setup(page, dashboard, "simulate")
    switch(page, "headless", True)
    page.page.locator("main input[name=seed]").click()
    page.page.keyboard.press("Control+A")
    page.page.keyboard.type("77")
    run = launch(page, dashboard)
    ended = dashboard.wait_run(run["id"], 180)
    assert option(ended["command"], "--seed") == "77"
    assert ended["status"] == "completed", ended["log"][-1500:]
    assert page.errors == [], page.errors


@pytest.fixture(scope="module")
def trained(dashboard: Dashboard, ladder: Path) -> str:
    """The ladder experiment registered, and a rig config that collects real
    data with a stand-in tracker, as a bench without its tracker would."""
    dashboard.post("/api/manage/register", {"path": str(ladder), "python": ""})
    fitted(
        dashboard, "bench-real", devices={"eyetracker": {"backend": "mouse_sim"}}, real_data=True
    )
    return dashboard.project("ladder_exp")["id"]


def choose_rig(page: Page, name: str) -> None:
    page.page.evaluate(
        "n => { const s = document.querySelector('main select[name=rig]'); s.value = n;"
        " s.dispatchEvent(new Event('change', {bubbles: true})); }",
        name,
    )
    page.settle(1200)
    page.page.evaluate("document.querySelectorAll('main details').forEach(d => { d.open = true })")


def test_a_training_stage_is_rehearsed_without_initials(
    page: Page, dashboard: Dashboard, trained: str, ladder: Path
) -> None:
    fitted(dashboard, "bench-fits")  # before the page is opened, so its Rig menu offers it
    setup(page, dashboard, "training", "ladder_exp")
    # The server's estimate of this very launch: the launch row is read once it has answered.
    with page.page.expect_response(
        lambda r: r.url.endswith("/api/estimate") and "(bench-fits)" in r.text()
    ) as asked:
        choose_rig(page, "bench-fits")
    estimate = asked.value.json()
    offered = page.page.evaluate(
        "[...document.querySelectorAll('main select[name=mode] option')].map(o => o.value)"
    )
    assert "training" in offered, offered
    assert {"ladder", "stage", "rehearse"} <= set(shown(page))
    assert "paramSet" not in shown(page)  # the stage names its own
    # On a development rig the stage itself is refused, and the row says so in the
    # server's words whichever of the page and the estimate spoke first.
    assert estimate["status"] == "refused", estimate
    said = " ".join(estimate["reason"].split())
    page.wait_text("This launch would be refused")
    page.page.wait_for_function(
        "said => (document.querySelector('#launch-note') || {textContent: ''})"
        r".textContent.replace(/\s+/g, ' ').includes(said)",
        arg=said,
    )
    note = " ".join(page.text("#launch-note").split())
    assert note.startswith("Cannot start.") and said in note, note
    assert "this machine's rig (bench-fits) is a development rig" in note
    assert "tick Rehearse, or use Test or Simulate" in note
    assert page.page.evaluate("K.rig('bench-fits').training_refusal") == estimate["reason"]
    assert page.page.locator("main [data-act=r4-start]").first.is_disabled()
    put(page, "usubject", "m01")
    put(page, "uinitials", "")
    switch(page, "rehearse", True)
    run = launch(page, dashboard)
    ended = dashboard.wait_run(run["id"], 240)
    assert ended["status"] == "completed", ended["log"][-1500:]
    command = ended["command"]
    assert option(command, "--mode") == "simulate" and "--initials" not in command
    assert option(command, "--ladder") == "shaping" and option(command, "--stage") == "look"
    assert "--params" not in command and "--task" not in command
    assert ended["training"] == {"ladder": "shaping", "stage": "look", "rehearse": True}
    filed = ladder / "data-training-rehearsal" / "shaping" / "look"
    records = list(filed.rglob("session.json"))
    assert records, list(filed.rglob("*"))[:20]
    assert not (ladder / "data-training").exists()
    no_children(dashboard)
    assert page.errors == [], page.errors


def test_training_on_a_stand_in_names_the_machines_rig_and_takes_simulate(
    page: Page, dashboard: Dashboard, trained: str
) -> None:
    setup(page, dashboard, "training", "ladder_exp")
    choose_rig(page, "bench-real")
    switch(page, "rehearse", False)
    put(page, "usubject", "m01")
    put(page, "uinitials", "MK")
    before = {r["id"] for r in dashboard.runs()}
    page.page.locator("main [data-act=r4-start]").first.click()
    page.wait_text("Not started.", "#launch-note")
    note = page.text("#launch-note")
    assert "this device is a stand-in in the rig file" in note
    own = Path(dashboard.rig("bench-real")["file"])
    assert str(own) in note and str(dashboard.state / "runs") not in note, note
    assert {r["id"] for r in dashboard.runs()} == before
    page.failed.clear()
    # Told to add --simulate, the launch goes out without the page's own
    # calibration preset, which run.py refuses beside a simulated tracker.
    put(page, "extra", "--simulate tracker --gaze autopilot")
    run = launch(page, dashboard)
    command = dashboard.get(f"/api/runs/{run['id']}")["command"]
    assert option(command, "--mode") == "training" and option(command, "--initials") == "MK"
    assert "--calibration-preset" not in command
    assert command[-4:] == ["--simulate", "tracker", "--gaze", "autopilot"]
    ended = dashboard.get(f"/api/runs/{run['id']}")
    if ended["status"] == "running":
        dashboard.post("/api/stop", {"id": run["id"]})
    ended = dashboard.wait_run(run["id"], 120)
    # A display that cannot hold its refresh rate (a machine with no GPU) is
    # refused by the session; nothing else may stop it.
    if ended["status"] == "failed":
        assert "stable refresh rate" in ended["log"], ended["log"][-1500:]
    no_children(dashboard)


def test_a_finished_session_fits_a_narrow_window(browser: object, dashboard: Dashboard) -> None:
    """With a session to show, Live session's status line (one line, cut
    short) and the recent runs pushed the page 45 px wider than a phone."""
    pid = dashboard.project("audit_scaffold")["id"]
    assert any(r["status"] == "completed" for r in dashboard.runs())
    narrow = Page(browser, dashboard, 390, 800)
    try:
        for route in ("#/live", "#/setup", "#/sessions", "#/results"):
            narrow.go(f"{route}?project={pid}")
            wider = narrow.page.evaluate(
                "document.documentElement.scrollWidth - document.documentElement.clientWidth"
            )
            assert wider <= 1, f"{route} is {wider} px wider than the window"
    finally:
        narrow.close()
