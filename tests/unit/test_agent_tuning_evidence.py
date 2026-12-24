"""``alhazen.agent.tuning.evidence``: an experiment run for real, and what is recorded.

The tests marked ``sandbox`` run an experiment inside the host's bubblewrap sandbox, as
``alhazen tune evidence`` does: they are skipped where there is none and fail where CI
requires one (conftest.py). The others need no sandbox: the parts that do not run
untrusted code, and the agreement between this path and a plain ``run.py``.
"""

from __future__ import annotations

import json
import os
import runpy
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from tests.unit.test_agent_session import GOOD, TASK_YAML, WRONG_MAPPING, project

from alhazen._scaffold import scaffold
from alhazen.agent.isolated import Checker, Step
from alhazen.agent.tuning import Evidence, Limits, collect, compare, load
from alhazen.agent.tuning import evidence as evidence_module
from alhazen.agent.tuning.compare import (
    block_counts,
    differences,
    intervals,
    key_table,
    press_to_picture,
    segments,
)
from alhazen.agent.tuning.recording import MAX_DELAY_S, Delays, Stream
from alhazen.agent.tuning.render import Pictures
from alhazen.display.psychopy_backend import psychopy_supports_this_python

PNG = b"\x89PNG\r\n\x1a\n"
TRIAL_LINE = '        tilt = float(setup.condition.params["tilt_deg"])\n'
assert TRIAL_LINE in GOOD
CRASHES = GOOD.replace(
    TRIAL_LINE,
    TRIAL_LINE + "        if setup.trial_index == 3:\n"
    '            raise RuntimeError("the third trial cannot be built")\n',
)
NEVER_ENDS = GOOD.replace(
    TRIAL_LINE,
    TRIAL_LINE + "        while setup.trial_index == 3:\n            pass\n",
)
# The interval between trials counted from the end of the bookkeeping, not from the trial.
AFTER_BOOKKEEPING = GOOD.replace(
    "    iti: Duration = Duration(ms=200)\n",
    '    iti: Duration = Duration(ms=200)\n    iti_timed_from: str = "after_bookkeeping"\n',
)
assert AFTER_BOOKKEEPING != GOOD


def scaffolded(tmp_path: Path, name: str = "tiny-probe") -> dict[str, bytes]:
    """The files ``alhazen new`` writes."""
    root = scaffold(name, tmp_path / "new")
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def a_window_can_open() -> bool:
    """Whether the pictures must be there: where CI requires the sandbox it has installed
    the X server too; elsewhere they are made when the host has both parts."""
    if not psychopy_supports_this_python():
        return False
    required = os.environ.get("ALHAZEN_REQUIRE_SANDBOX", "").strip() not in ("", "0")
    return required or shutil.which("Xvfb") is not None


# ------------------------------------------------------------------ in the sandbox
@pytest.mark.sandbox
@pytest.mark.slow
def test_sessions_beyond_the_limit_are_named_as_not_run(tmp_path):
    evidence = collect(scaffolded(tmp_path), limits=Limits(sessions=0))
    assert evidence.sessions == [] and len(evidence.listing["left_out"]) == 1
    (missing,) = [m for m in evidence.not_produced if m["part"] == "sessions"]
    assert missing["why"].startswith("1 of the 1 sessions run.py declares were not run")


@pytest.mark.sandbox
@pytest.mark.slow
def test_a_scaffolded_experiment_is_run_twice_and_rendered(tmp_path):
    out = tmp_path / "evidence"
    evidence = collect(scaffolded(tmp_path), images=out, limits=Limits(rendered_trials=3))
    evidence.write(out)
    assert evidence.isolation == "bubblewrap"
    assert evidence.listing == {"declared": 1, "problem": "", "left_out": []}
    (session,) = evidence.sessions
    assert (session["task"], session["parameters"], session["seed"]) == ("tiny-probe", None, 1)
    # The settings run.py gave the session, as it gave them.
    assert session["settings"]["iti"]["ms"] == 500
    assert session["settings"]["iti_timed_from"] == "trial_end"
    assert session["settings"]["mode"] == "run"
    for clock in ("still", "moving"):
        run = session["runs"][clock]
        assert (run["outcome"], run["reason"]) == ("finished", "")
        # The shipped trial count (n_per_condition: 10), not a rehearsal's.
        assert len(run["trials"]) == 10
        row = run["trials"][0]
        assert row["alhazen"]["completed"] is True and row["alhazen"]["trial_index"] == 1
        assert row["condition"] == {"condition": "fixate"}
        assert "t_trial_start" in row["times"]
        assert row["experiment"] and not set(row["experiment"]) & set(row["alhazen"])
        names = [e["name"] for e in run["events"] if e["n"] == 1]
        assert names == ["TRIAL_START", "FIX_ON", "FIX_ACQUIRED", "TRIAL_END"]
    still, moving = (intervals(session["runs"][c]) for c in ("still", "moving"))
    gaps = still["trial end to the next trial start"]
    assert len(gaps) == 9 and all(gap == pytest.approx(500.0) for gap in gaps)
    # The interval is timed from the trial's end, so writing the row is inside it until it
    # takes longer than the interval; building the next trial always comes after it.
    built = [t["delay_build_s"] for t in session["runs"]["moving"]["trials"][1:]]
    written = [t["delay_write_s"] for t in session["runs"]["moving"]["trials"]]
    assert max(written) > 0.5 and all(0 <= d <= MAX_DELAY_S for d in built + written)
    assert moving["trial end to the next trial start"] == pytest.approx(
        [max(500.0, 1000 * w) + 1000 * b for w, b in zip(written, built, strict=False)]
    )

    rendered = session["rendered"]
    if a_window_can_open():
        assert (rendered["outcome"], rendered["reason"]) == ("rendered", "")
        assert evidence.not_produced == []
        assert [t["n"] for t in rendered["trials"]] == [1, 2, 3]
        for trial in rendered["trials"]:
            assert trial["same_condition_as_session"] and not trial["thinned"]
            point, blank = trial["pictures"]
            # One frame to acquire the point and thirty to hold it (500 ms at 60 Hz), then
            # the empty screen: two flips, and the half-second interval between trials.
            assert (point["first_frame"], point["frames"]) == (0, 31)
            assert point["ms"] == pytest.approx(31 * 1000 / 60, abs=0.01)
            assert [e["name"] for e in point["events"]] == ["FIX_ON", "FIX_ACQUIRED"]
            assert (blank["first_frame"], blank["frames"]) == (31, 2)
            assert blank["ms"] == pytest.approx(1000 / 60 + 500, abs=0.01)
            assert [e["name"] for e in blank["events"]] == ["TRIAL_END"]
            for picture in (point, blank):
                assert (out / picture["image"]).read_bytes().startswith(PNG)
        from PIL import Image

        with Image.open(out / rendered["trials"][0]["pictures"][0]["image"]) as image:
            assert image.size == (1920, 1080)
            # The fixation point on its background, not an empty frame.
            low, high = image.convert("L").getextrema()
            assert high - low > 50
        # The same pixels in every trial: two pictures in all, by their hashes.
        assert len({p["hash"] for t in rendered["trials"] for p in t["pictures"]}) == 2
    else:
        assert rendered["outcome"] != "rendered" and rendered["reason"]
        assert {"part": "pictures", "why": rendered["reason"]} in evidence.not_produced

    text = (out / "evidence.json").read_text(encoding="utf-8")
    assert str(tmp_path) not in text and os.path.expanduser("~") not in text
    assert "/tmp/" not in text
    again = load(out)
    assert again.as_dict() == json.loads(text)
    unlike = differences(compare(evidence, again))
    assert [r.measure for r in unlike] == ["not produced: pictures"] * (not a_window_can_open())


@pytest.mark.sandbox
@pytest.mark.slow
def test_keys_are_recorded_and_a_growing_interval_shows_only_on_the_moving_clock():
    reference = collect(project(GOOD))
    (session,) = reference.sessions
    still = session["runs"]["still"]
    assert still["outcome"] == "finished" and len(still["trials"]) == 8
    assert sorted(k["key"] for k in still["keys"]) == ["left"] * 4 + ["right"] * 4
    assert key_table(session) == {
        key: {
            "presses": 4,
            "followed by an event within a frame": 4,
            "trials ended as": {"completed, success": 4},
        }
        for key in ("left", "right")
    }
    # No folder for the pictures was given, and the record says so.
    assert session["rendered"]["outcome"] == "not_produced"
    assert reference.not_produced == [
        {"part": "pictures", "why": "no folder was given for the pictures"}
    ]

    # No pictures on either side: listed as not measured, beside what was.
    no_pictures = "not produced: pictures"
    swapped = differences(compare(reference, collect(project(WRONG_MAPPING))))
    assert {row.measure for row in swapped} == {
        no_pictures,
        "session 1: key 'left': trials ended as",
        "session 1: key 'right': trials ended as",
    }

    late = differences(compare(reference, collect(project(AFTER_BOOKKEEPING))))
    late = [row for row in late if row.measure != no_pictures]
    assert late and all("(moving clock)" in row.measure for row in late)
    gap = next(r for r in late if "trial end to the next trial start" in r.measure)
    # The whole 50 ms interval now follows the bookkeeping instead of holding it.
    assert gap.difference["median"] == pytest.approx(50.0, abs=0.01)


# The tilt task with something to see: a fixation point up until the key is pressed.
# The usual simulated subject: it asks the time itself and presses 300 ms after the cue.
TIMED_OBSERVER = """class ScriptedObserver:
    def __init__(self{argument}) -> None:
        self._tilt: float | None = None
        self._due: float | None = None

    def on_event(self, event) -> None:
        if event.name == "TRIAL_START":
            self._tilt = float(event.payload["tilt_deg"])
            self._due = None
        elif event.name == "RESPONSE_CUE" and self._tilt is not None:
            self._due = {now}() + 0.3

    def poll(self) -> ResponseSample:
        if self._due is None or self._tilt is None or {now}() < self._due:
            return ResponseSample()
        self._due = None
        return ResponseSample(keys=(KEY_FOR_TILT[self._tilt],))


"""


def timed(argument: str, now: str) -> str:
    start, end = GOOD.index("class ScriptedObserver:"), GOOD.index("class TiltTaskTask(Task):")
    observer = TIMED_OBSERVER.format(argument=argument, now=now)
    return (
        GOOD[:start].replace("import numpy", "import time\n\nimport numpy")
        + (
            observer.replace(
                "self._due: float | None = None",
                "self._now = now\n" + " " * 8 + "self._due: float | None = None",
            )
            if argument
            else observer
        )
        + GOOD[end:]
    )


@pytest.mark.sandbox
@pytest.mark.slow
@pytest.mark.parametrize(
    ("argument", "now"),
    [
        ("", "time.monotonic"),  # called where it is needed
        (", now=time.monotonic", "self._now"),  # bound when the module is imported
        (", now=time.perf_counter", "self._now"),
    ],
)
def test_a_simulated_subject_that_asks_the_time_itself_is_on_the_session_clock(argument, now):
    # A second to answer: in real time the whole session is over before the press is due.
    yaml = TASK_YAML.replace("ms: 30000}", "ms: 1000}")
    (session,) = collect(project(timed(argument, now), yaml)).sessions
    for clock in ("still", "moving"):
        run = session["runs"][clock]
        assert (run["outcome"], len(run["trials"])) == ("finished", 8), clock
        assert [t["alhazen"]["outcome"] for t in run["trials"]] == ["CORRECT"] * 8, clock
        assert sorted(k["key"] for k in run["keys"]) == ["left"] * 4 + ["right"] * 4, clock


DRAWN = GOOD.replace(
    'stimuli={"grating": NullStimulus("grating")}',
    'stimuli={"grating": make_fixation(setup.display, setup.screen, 0.5)}',
).replace(
    "from alhazen.task import phases\n",
    "from alhazen.stimuli.fixation import make_fixation\nfrom alhazen.task import phases\n",
)
assert DRAWN.count("make_fixation") == 2


@pytest.mark.sandbox
@pytest.mark.slow
def test_a_picture_that_a_key_press_ended_is_marked_in_the_timeline(tmp_path):
    evidence = collect(project(DRAWN), images=tmp_path, limits=Limits(rendered_trials=2))
    (session,) = evidence.sessions
    rendered = session["rendered"]
    if not a_window_can_open():
        # Python 3.13 has no PsychoPy, a host may have no Xvfb: said, and nothing drawn.
        assert rendered["outcome"] != "rendered" and rendered["trials"] == []
        assert [m["part"] for m in evidence.not_produced] == ["pictures"]
        assert [r.measure for r in differences(compare(evidence, evidence))] == [
            "not produced: pictures"
        ]
        return
    assert (rendered["outcome"], len(rendered["trials"])) == ("rendered", 2)
    # One trial of each tilt, though the first two trials of this seed are the same one.
    assert sorted(t["condition"]["tilt_deg"] for t in rendered["trials"]) == [-10.0, 10.0]
    for trial in rendered["trials"]:
        point, blank = trial["pictures"]
        assert point["hash"] != blank["hash"]
        assert [e["name"] for e in point["events"]] == ["RESPONSE_CUE", "RESPONSE"]
        assert [k["frame"] for k in point["keys"]] == [1] and blank["keys"] == []
        assert blank["first_frame"] == point["frames"] == 3
        assert [s["kind"] for s in segments(trial)] == ["key", "fixed"]
    assert press_to_picture(session) == [2, 2]
    assert differences(compare(evidence, evidence)) == []


@pytest.mark.sandbox
@pytest.mark.slow
def test_the_screen_of_a_break_between_blocks_is_not_a_picture_of_the_trial(tmp_path):
    two_blocks = TASK_YAML.replace(
        "n_per_condition: 4", "n_per_condition: 2\n  blocks:\n    n_blocks: 2"
    )
    assert "n_blocks" in two_blocks
    evidence = collect(
        project(DRAWN, two_blocks), images=tmp_path, limits=Limits(rendered_trials=6)
    )
    (session,) = evidence.sessions
    assert block_counts(session) == [4, 4]
    if not a_window_can_open():
        assert session["rendered"]["trials"] == []
        return
    assert session["rendered"]["outcome"] == "rendered"
    # The fourth trial is followed by the break, whose own screen is left out.
    shapes = [
        [(p["first_frame"], p["frames"]) for p in t["pictures"]]
        for t in session["rendered"]["trials"]
    ]
    assert shapes == [[(0, 3), (3, 1)]] * 6


@pytest.mark.sandbox
def test_an_experiment_that_crashes_is_an_outcome_not_an_exception():
    evidence = collect(project(CRASHES))
    (session,) = evidence.sessions
    for clock in ("still", "moving"):
        run = session["runs"][clock]
        assert run["outcome"] == "crashed"
        assert "RuntimeError: the third trial cannot be built" in run["reason"]
        assert [t["recorded"] for t in run["trials"]] == [True, True, False]
    assert session["rendered"]["outcome"] == "not_produced"
    rows = {r.measure: r for r in differences(compare(collect(project(GOOD)), evidence))}
    assert rows["session 1: outcome (still clock)"].candidate == "crashed"


@pytest.mark.sandbox
def test_an_experiment_that_never_ends_is_stopped_and_says_so():
    evidence = collect(project(NEVER_ENDS), limits=Limits(step_seconds=8, total_seconds=120))
    (session,) = evidence.sessions
    run = session["runs"]["still"]
    assert run["outcome"] == "timed_out"
    assert "stopped at its time limit" in run["reason"] and "2 recorded" in run["reason"]
    assert [t["recorded"] for t in run["trials"]] == [True, True, False]


@pytest.mark.sandbox
def test_a_run_py_that_cannot_be_read_gives_evidence_that_says_so(tmp_path):
    files = {**project(GOOD), "run.py": b"TASKS = {\n"}
    evidence = collect(files, images=tmp_path)
    assert evidence.sessions == []
    assert "run.py could not be read: SyntaxError" in evidence.listing["problem"]
    assert [m["part"] for m in evidence.not_produced] == ["sessions", "pictures"]
    assert list(tmp_path.iterdir()) == []


# ------------------------------------------------------------------ without one
def test_without_a_sandbox_nothing_is_run_and_the_evidence_says_why(monkeypatch):
    monkeypatch.setattr(Checker, "detect", classmethod(lambda cls, protect=(): (None, "no bwrap")))
    monkeypatch.setattr(
        Checker, "run_module", lambda *a, **k: pytest.fail("ran code without a sandbox")
    )
    evidence = collect(project(GOOD))
    assert evidence.sessions == [] and evidence.isolation == ""
    assert evidence.not_produced == [
        {"part": "sessions", "why": "no bwrap"},
        {"part": "pictures", "why": "no bwrap"},
    ]
    assert Evidence.from_dict(json.loads(json.dumps(evidence.as_dict()))) == evidence


def test_the_session_is_built_with_the_settings_run_py_gives_it(tmp_path, monkeypatch):
    """The evidence path and a plain ``python run.py`` hand ``build_session`` the same
    arguments; the evidence path adds the clock and nothing else."""
    import alhazen.session.builder as builder
    from alhazen.agent.tuning import inside
    from alhazen.testing import FakeClock

    root = scaffold("settings-probe", tmp_path / "new")
    out = tmp_path / "tuning"
    out.mkdir()
    monkeypatch.chdir(root)
    monkeypatch.syspath_prepend(str(root / "src"))
    monkeypatch.setattr(sys, "argv", list(sys.argv))
    seen: list[dict[str, Any]] = []

    def stop_here(**arguments: Any) -> Any:
        seen.append(arguments)
        raise KeyboardInterrupt  # a stop, before anything is opened or written

    monkeypatch.setattr(builder, "build_session", stop_here)
    request = {"do": "session", "task": "settings-probe", "parameters": None, "seed": 7}
    try:
        inside.run_session(request, root, out)
        monkeypatch.setattr(builder, "build_session", stop_here)
        sys.argv = [str(root / "run.py"), *inside.arguments(request, out / "rig.yaml")]
        with pytest.raises(SystemExit):
            runpy.run_path(str(root / "run.py"), run_name="__main__")
    finally:
        for name in [m for m in sys.modules if m.split(".")[0] == "settings_probe"]:
            del sys.modules[name]
    evidence_path, plain = seen
    assert isinstance(evidence_path.pop("clock"), FakeClock)
    assert set(evidence_path) == set(plain)
    assert {"iti", "iti_timed_from", "iti_error_timeout", "seed", "mode"} <= set(plain)
    for name, value in plain.items():
        given = evidence_path[name]
        if name in ("task", "tracker", "experiment"):
            assert type(given).__qualname__ == type(value).__qualname__, name
        else:
            assert given == value, name
    assert plain["seed"] == 7 and plain["mode"] == "run"
    # And the record's settings are those arguments.
    line = json.loads((out / "record.jsonl").read_text(encoding="utf-8").splitlines()[0])
    assert line["k"] == "settings" and line["iti"] == {"ms": 500.0, "frames": None}
    assert line["iti_timed_from"] == "trial_end" and line["seed"] == 7


def test_importing_alhazen_or_its_agent_does_not_load_the_tuning_package():
    code = (
        "import sys, alhazen, alhazen.agent, alhazen.cli.main\n"
        "assert not [m for m in sys.modules if m.startswith('alhazen.agent.tuning')]\n"
        "from alhazen.agent import tuning\n"
        "assert not [m for m in sys.modules if m.startswith('alhazen.agent.tuning.')]\n"
        "tuning.compare\n"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr


def test_the_moving_clock_s_amounts_depend_on_the_seed_and_the_trial_alone():
    one, same, other = Delays(3, True), Delays(3, True), Delays(4, True)
    gaps = [one.writing(n) + one.building(n + 1) for n in range(1, 200)]
    assert gaps == [same.writing(n) + same.building(n + 1) for n in range(1, 200)]
    assert gaps != [other.writing(n) + other.building(n + 1) for n in range(1, 200)]
    assert 0 <= min(gaps) < 0.1 and 1.4 < max(gaps) <= MAX_DELAY_S
    assert one.building(1) == 0.0  # nothing came before the first trial
    still = Delays(3, False)
    assert {still.writing(n) + still.building(n) for n in range(1, 50)} == {0.0}


def test_the_trials_to_render_show_as_many_conditions_as_they_can():
    trials = [{"n": n, "condition": {"c": c}} for n, c in enumerate("aaabacaadaaaaaaaaaae", 1)]
    assert evidence_module.choose(trials, 4) == [1, 4, 6, 9]
    assert evidence_module.choose(trials, 6) == [1, 2, 4, 6, 9, 20]
    assert evidence_module.choose(trials[:2], 6) == [1, 2]
    assert evidence_module.choose([], 6) == []


def test_a_moving_stimulus_keeps_evenly_spaced_images_and_says_so(tmp_path):
    saved: list[str] = []

    def save(path: Path) -> None:
        saved.append(path.name)
        path.write_bytes(PNG)

    pictures = Pictures(Stream(tmp_path / "record.jsonl"), tmp_path, frozenset({1, 2}), 8)
    pictures.begin(1, 0.0)
    for frame in range(100):
        pictures.frame(bytes([frame]), save, frame / 60)
    pictures.begin(2, 2.0)
    for frame in range(30):
        pictures.frame(b"same", save, 2 + frame / 60)
    pictures.end(3.0)
    lines = [json.loads(x) for x in (tmp_path / "record.jsonl").read_text().splitlines()]
    moving, held = (x for x in lines if x["k"] == "shown")
    # Every change is in the record; the images kept are every sixteenth.
    assert sum(1 for x in lines if x["k"] == "picture" and x["n"] == 1) == 100
    assert moving["thinned"] and moving["frames"] == 100
    assert [int(name[-9:-4]) for name in moving["kept"]] == list(range(0, 100, 16))
    assert len(saved) < 40
    assert (held["thinned"], held["frames"], len(held["kept"])) == (False, 30, 1)
    on_disk = sorted(p.name for p in tmp_path.glob("*.png"))
    assert on_disk == sorted([*moving["kept"], *held["kept"]])


def test_a_folder_the_experiment_replaced_with_a_link_is_not_read(tmp_path):
    outside = tmp_path / "outside"
    (outside / "pictures").mkdir(parents=True)
    (outside / "record.jsonl").write_text('{"k": "end", "status": "finished"}\n')
    (outside / "listing.json").write_text('{"sessions": [{"task": "t"}]}')
    (outside / "pictures" / "trial-0001-picture-00000.png").write_bytes(PNG + b"host file")
    work = tmp_path / "check"
    work.mkdir()
    (work / "tuning").symlink_to(outside, target_is_directory=True)
    assert evidence_module._lines(work) == []
    assert evidence_module._read_listing(work)["sessions"] == []
    kept = evidence_module._keep_image(work, tmp_path / "out", "trial-0001-picture-00000.png")
    assert kept is None and not (tmp_path / "out").exists()


def test_a_session_run_py_left_with_a_status_says_what_it_printed_last():
    from alhazen.agent.isolated import Step

    step = Step("render", False, 3.0, 0, False, "Traceback\nno window: the driver is missing\n")
    record = {"trials": [], "end": {"status": "stopped", "reason": "run.py ended with status 1"}}
    assert evidence_module._outcome(step, record, "rendered") == (
        "stopped",
        "run.py ended with status 1: no window: the driver is missing",
    )


def test_a_psychopy_that_does_not_import_leaves_the_pictures_not_produced(tmp_path, monkeypatch):
    import importlib

    from alhazen.agent.isolated import Step
    from alhazen.agent.tuning import inside, render

    class Server:
        stopped = False

        def terminate(self) -> None:
            self.stopped = True

    server = Server()
    module = importlib.import_module

    def no_glu(name: str, package: str | None = None) -> Any:
        if name == "psychopy.visual":
            raise ImportError('Library "GLU" not found.')
        return module(name, package)

    monkeypatch.setattr(inside.importlib.util, "find_spec", lambda name: object())
    monkeypatch.setattr(render, "start_x_server", lambda width, height: server)
    monkeypatch.setattr(render, "use_system_fonts", lambda out: None)
    monkeypatch.setattr(inside.importlib, "import_module", no_glu)
    (tmp_path / "tuning").mkdir()
    inside.run_session({"seed": 1, "do": "render"}, tmp_path, tmp_path / "tuning")

    assert server.stopped
    lines = evidence_module._lines(tmp_path)
    record = {"trials": [], "end": lines[-1]}
    step = Step("render", True, 1.0, 0, False, "")
    assert evidence_module._outcome(step, record, "rendered") == (
        "no_window",
        'PsychoPy could not be imported (ImportError: Library "GLU" not found.), '
        "so no window opens",
    )


# ---------------------------------------------------------------- a step a limit ended
@pytest.mark.parametrize(
    ("status", "said"),
    [
        (152, "the step was ended by SIGXCPU (the step's limit on processor time)"),  # wrapped
        (-24, "the step was ended by SIGXCPU (the step's limit on processor time)"),
        (153, "the step was ended by SIGXFSZ (the step's limit on the size of a file)"),
        (-11, "the step was ended by SIGSEGV"),
        (0, ""),
        (1, ""),
        (None, ""),
    ],
)
def test_a_step_that_a_signal_ended_names_the_signal_and_its_limit(status, said):
    assert evidence_module.ended_by_signal(status) == said


def test_a_killed_step_s_reason_is_the_signal_and_not_the_last_line_printed():
    step = Step("session", False, 284.0, 152, False, "seed: 1 (as given with --seed)\n")
    trials = [{"recorded": True}, {"recorded": True}, {"recorded": False}]
    assert evidence_module._outcome(step, {"trials": trials, "end": {}}, "finished") == (
        "killed",
        "the step was ended by SIGXCPU (the step's limit on processor time), "
        "with 3 trials built and 2 recorded",
    )


class StoppedEarly:
    """A checker whose rendering step was killed after ``rendered`` trials."""

    def __init__(self, rendered: int, status: int | None = 152) -> None:
        self.rendered, self.status, self.asked_for = rendered, status, {}
        self.unfinished: set[int] = set()

    def run_module(self, files, module, arguments, **asked):
        self.asked_for = asked
        trials = [
            {"n": n, "condition": {"c": n}, "recorded": n not in self.unfinished}
            for n in range(1, 13)
        ]
        record = {"trials": trials, "end": {}, "rendered": trials[: self.rendered]}
        step = Step("rendered trials", False, 284.0, self.status, self.status is None, "seed: 1")
        return step, record


def render(checker: StoppedEarly, tmp_path: Path) -> dict[str, Any]:
    request = {"do": "render", "trials": list(range(1, 13))}
    session = [{"n": n, "condition": {"c": n}} for n in range(1, 13)]
    return evidence_module._render(
        checker,
        {},
        request,
        Limits().render_seconds,
        Limits(),
        tmp_path / "session-01",
        session,  # type: ignore[arg-type]
    )


def test_a_rendering_that_stops_early_keeps_its_trials_and_says_how_many_are_missing(tmp_path):
    checker = StoppedEarly(10)
    rendered = render(checker, tmp_path)
    assert (rendered["outcome"], rendered["asked"], rendered["missing"]) == ("partial", 12, 2)
    assert [t["n"] for t in rendered["trials"]] == list(range(1, 11))
    assert rendered["reason"] == (
        "2 of the 12 trials asked for were not rendered: the step was ended by SIGXCPU "
        "(the step's limit on processor time), with 12 trials built and 12 recorded"
    )
    # The step has the rendering's own time, and processor time for every processor.
    assert checker.asked_for["seconds"] == Limits().render_seconds
    assert checker.asked_for["cpu_seconds"] == Limits().render_seconds * (os.cpu_count() or 1)

    # The last trial asked for was being shown when the step was ended: not a whole trial.
    cut = StoppedEarly(12)
    cut.unfinished = {12}
    inside_a_trial = render(cut, tmp_path)
    assert (inside_a_trial["outcome"], inside_a_trial["missing"]) == ("partial", 1)
    assert [t["n"] for t in inside_a_trial["trials"]] == list(range(1, 12))

    timed_out = render(StoppedEarly(3, status=None), tmp_path)
    assert (timed_out["outcome"], timed_out["missing"]) == ("partial", 9)
    assert "stopped at its time limit after 284 s" in timed_out["reason"]

    nothing = render(StoppedEarly(0), tmp_path)
    assert (nothing["outcome"], nothing["missing"], nothing["trials"]) == ("killed", 12, [])


def test_the_processor_time_of_a_step_is_its_own_seconds_unless_more_is_given(monkeypatch):
    from alhazen.agent import isolated

    given: list[int] = []
    monkeypatch.setattr(isolated, "_limits", lambda seconds: given.append(seconds))
    checker = Checker(lambda argv, work: [sys.executable, "-c", "pass"], "none (test)")
    for cpu in (None, 80.0):
        checker.run_module({}, "x", name="s", seconds=20, read=lambda work: None, cpu_seconds=cpu)
    assert given[0] in (24, 25) and given[1] == 85  # the step's own, less what had passed
