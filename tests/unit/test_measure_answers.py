"""Measure rig's prompts answered on the experiment dashboard (alhazen.modes.measure_answers).

A measurement asks a person through the Operator: by default the rig's window
and keyboard. With --measure-answers the prompt goes into the status file and
its answer comes back in a file the dashboard writes, so the parameters can be
declared on the dashboard, the run left to itself, and the readings typed
there.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest

from alhazen.cli.rig_measurements import (
    ANSWERS,
    RigMeasureRuns,
    answer_prompt,
    check_inputs,
    input_names,
)
from alhazen.modes import measure_jobs
from alhazen.modes.measure import Measurement
from alhazen.modes.measure_answers import (
    ON_THE_DASHBOARD,
    AnswerFileOperator,
    read_answer,
    write_answer,
)
from alhazen.modes.measure_builtin import builtin_jobs
from alhazen.modes.measure_jobs import Devices, MeasurementJob, OperatorCancelled, StatusFile


class Desk:
    """The dashboard, scripted: answers each published prompt from a list, in order."""

    def __init__(self, path: Path, answers: list[dict]) -> None:
        self.path = path
        self.answers = list(answers)
        self.prompts: list[dict | None] = []
        self.shown: list[str] = []

    def publish(self, prompt):
        self.prompts.append(prompt)

    def sleep(self, _seconds):
        # Called only while a prompt waits: answer the latest one.
        current = next(p for p in reversed(self.prompts) if p is not None)
        write_answer(self.path, current["id"], self.answers.pop(0))


def operator(tmp_path, answers, **kwargs):
    desk = Desk(tmp_path / ANSWERS, answers)
    ids = iter(f"p{i}" for i in range(100))
    op = AnswerFileOperator(
        desk.path,
        desk.publish,
        show=desk.shown.append,
        sleep=desk.sleep,
        new_id=lambda: next(ids),
        **kwargs,
    )
    return op, desk


class TestTheOperator:
    def test_a_number_is_asked_on_the_dashboard_and_the_prompt_cleared(self, tmp_path):
        op, desk = operator(tmp_path, [{"value": "1.25"}])
        value = op.ask_number(
            "reward.volume.volume_ml", "Volume read", unit="mL", low=0.001, high=1000
        )
        assert value == 1.25
        first = desk.prompts[0]
        assert first["kind"] == "number" and first["unit"] == "mL"
        assert (first["low"], first["high"]) == (0.001, 1000)
        assert desk.prompts[-1] is None
        # The rig's window, when open, says where the answer is awaited.
        assert desk.shown == [f"Volume read\n\n{ON_THE_DASHBOARD}"]

    def test_an_answer_left_for_another_prompt_never_answers_this_one(self, tmp_path):
        path = tmp_path / ANSWERS
        write_answer(path, "old", {"value": "99"})
        calls = []

        def sleep(_s):
            calls.append(1)
            write_answer(path, "p0", {"value": "3"})

        op = AnswerFileOperator(path, lambda _p: None, sleep=sleep, new_id=lambda: "p0")
        assert op.ask_number("x.y", "n", unit="", low=0, high=10) == 3
        assert calls  # it waited past the stale answer

    @pytest.mark.parametrize(
        ("bad", "why"), [("abc", "is not a number"), ("12", "is outside 0 to 10"), ("nan", "")]
    )
    def test_a_wrong_number_is_asked_again_with_the_reason(self, tmp_path, bad, why):
        op, desk = operator(tmp_path, [{"value": bad}, {"value": "4"}])
        assert op.ask_number("x.y", "n", unit="", low=0, high=10) == 4
        asked = [p for p in desk.prompts if p]
        assert len(asked) == 2 and asked[0]["id"] != asked[1]["id"]
        assert asked[0]["problem"] is None and why in asked[1]["problem"]

    def test_cancel_stops_the_measurement(self, tmp_path):
        op, desk = operator(tmp_path, [{"cancel": True}])
        with pytest.raises(OperatorCancelled, match="on the dashboard"):
            op.ask_number("x.y", "n", unit="", low=0, high=10)
        assert desk.prompts[-1] is None

    @pytest.mark.parametrize(
        ("answer", "expected"),
        [({"answer": True}, True), ({"answer": False}, False), ({"cancel": True}, False)],
    )
    def test_a_yes_is_only_an_explicit_yes(self, tmp_path, answer, expected):
        op, desk = operator(tmp_path, [answer])
        assert op.confirm("reward.volume.arm", "ARM THE PUMP?") is expected
        assert desk.prompts[0]["kind"] == "confirm" and desk.prompts[-1] is None

    def test_tell_goes_to_the_rigs_window(self, tmp_path):
        told = []
        window = type("W", (), {"tell": lambda self, text: told.append(text)})()
        op = AnswerFileOperator(tmp_path / ANSWERS, lambda _p: None, window=window)
        op.tell("Look at the cross")
        assert told == ["Look at the cross"]

    def test_the_wait_keeps_the_live_monitor_current(self, tmp_path):
        idles = []
        op, _desk = operator(tmp_path, [{"value": "1"}], idle=lambda: idles.append(1))
        op.ask_number("x.y", "n", unit="", low=0, high=10)
        assert idles


class TestTheAnswerFile:
    def test_only_a_value_a_yes_or_no_or_a_cancel_is_written(self, tmp_path):
        path = tmp_path / ANSWERS
        assert write_answer(path, "p1", {"value": 2.5})["value"] == 2.5
        assert read_answer(path)["id"] == "p1"
        for bad in ({}, {"value": True}, {"value": None}, {"answer": "yes"}, {"value": "x" * 65}):
            with pytest.raises(ValueError):
                write_answer(path, "p1", bad)
        with pytest.raises(ValueError):
            write_answer(path, "", {"value": 1})

    def test_the_dashboard_answers_only_the_prompt_waiting_now(self, tmp_path):
        status = {"answers": "dashboard", "prompt": {"id": "p7", "kind": "number"}}
        answer_prompt(tmp_path, status, {"prompt": "p7", "value": "3"})
        assert read_answer(tmp_path / ANSWERS)["value"] == "3"
        with pytest.raises(ValueError, match="has been answered"):
            answer_prompt(tmp_path, status, {"prompt": "p6", "value": "3"})
        with pytest.raises(ValueError, match="answered at the rig"):
            answer_prompt(tmp_path, {"answers": "rig", "prompt": None}, {"prompt": "p7"})


class TestTheStatusFile:
    def test_the_prompt_and_where_it_is_answered_are_in_the_status_file(self, tmp_path):
        path = tmp_path / "measure-status.json"
        status = StatusFile(path, answers="dashboard")
        report = measure_jobs.JobsReport(rig_path="r", selected=[], records=[], provenance={})
        status.write(report, None)
        status.prompt({"id": "p1", "kind": "confirm", "text": "Arm?"})
        written = json.loads(path.read_text(encoding="utf-8"))
        assert written["answers"] == "dashboard" and written["prompt"]["id"] == "p1"
        status.prompt(None)
        assert json.loads(path.read_text(encoding="utf-8"))["prompt"] is None
        StatusFile(path).write(report, None)
        assert json.loads(path.read_text(encoding="utf-8"))["answers"] == "rig"


class TestParametersInAdvance:
    CATALOG = [
        {
            "key": "reward.volume",
            "title": "Juice per pulse",
            "inputs": ["trains (count)", "pulse_ms (ms)", "volume_ml (mL)"],
            "results": ["volume_ml"],
        },
        {"key": "monitor.refresh", "title": "Refresh", "inputs": ["flips (count)"]},
    ]

    def test_parameters_become_measure_inputs_and_empty_ones_are_asked(self):
        pairs = check_inputs(
            self.CATALOG,
            ["reward.volume"],
            {"reward.volume.trains": "3", "reward.volume.pulse_ms": " "},
        )
        assert pairs == ["reward.volume.trains=3"]

    @pytest.mark.parametrize(
        ("inputs", "why"),
        [
            ({"reward.volume.volume_ml": "1.2"}, "takes no parameter 'volume_ml'"),
            ({"monitor.refresh.flips": "60"}, "not a selected measurement"),
            ({"reward.volume.speed": "1"}, "takes no parameter 'speed'"),
            ({"reward.volume.trains": "3\n--rig x"}, "one line"),
            ({"reward.volume.trains": True}, "a name and a value"),
        ],
    )
    def test_a_reading_or_an_unknown_name_is_refused(self, inputs, why):
        with pytest.raises(ValueError, match=why):
            check_inputs(self.CATALOG, ["reward.volume"], inputs)

    def test_the_beakers_volume_is_a_reading_not_a_parameter(self):
        volume = next(j for j in builtin_jobs() if j.key == "reward.volume").describe()
        assert volume["results"] == ["volume_ml"]
        assert "volume_ml" not in input_names(volume)
        assert input_names(volume, parameters_only=False)[-1] == "volume_ml"

    def test_a_result_must_be_one_of_the_inputs(self):
        with pytest.raises(ValueError, match="are not inputs"):
            MeasurementJob("a.b", "G", "t", "d", 1, lambda ctx: None, results=("x",))

    def test_the_rigs_page_sends_them_with_the_answers_file(self, tmp_path):
        runs = RigMeasureRuns.__new__(RigMeasureRuns)
        runs.python = "python"
        command = runs.command(
            tmp_path / "rig.yaml",
            ["reward.volume"],
            tmp_path,
            subject=None,
            windowed=False,
            inputs=["reward.volume.trains=3"],
            answers=True,
        )
        assert command[command.index("--measure-input") + 1] == "reward.volume.trains=3"
        assert command[command.index("--measure-answers") + 1] == str(tmp_path / ANSWERS)


class TestTheRunEndToEnd:
    def test_declared_parameters_are_used_and_the_reading_comes_from_the_dashboard(
        self, tmp_path, monkeypatch, capsys
    ):
        """The whole path through `alhazen run --mode measure`: a parameter given in
        advance, an arming yes and a reading answered through the answers file while the
        run waits, nothing typed on the rig."""
        from alhazen.cli.main import main
        from alhazen.modes import measure_builtin

        def measure(ctx):
            trains = ctx.number("trains", "How many trains", unit="trains", low=1, high=10)
            if not ctx.confirm("arm", "ARM?"):
                raise OperatorCancelled("not armed")
            volume = ctx.number("volume_ml", "Volume read", unit="mL", low=0.001, high=100)
            return Measurement(
                "fake volume",
                f"{volume / trains:g} mL per train",
                True,
                {"trains": trains, "volume_ml": volume},
            )

        fake = MeasurementJob(
            "fake.volume",
            "Reward",
            "Fake",
            "d",
            1,
            measure,
            needs=frozenset({"operator"}),
            inputs=("trains (count)", "volume_ml (mL)"),
            results=("volume_ml",),
        )
        monkeypatch.setattr(measure_jobs, "installed_jobs", lambda: {fake.key: fake})
        monkeypatch.setattr(measure_builtin, "rig_devices", lambda *a, **k: Devices({}))
        monkeypatch.chdir(tmp_path)
        rig_file = tmp_path / "rig-bench.yaml"
        rig_file.write_text(
            "monitor: {width_px: 1920, height_px: 1080, width_cm: 52.0, distance_cm: 57.0, "
            "refresh_rate_hz: 60.0}\ndata_root: data\n",
            encoding="utf-8",
        )
        status_path, answers = tmp_path / "measure-status.json", tmp_path / ANSWERS
        replies = {"confirm": {"answer": True}, "number": {"value": "1.5"}}
        seen: list = []
        finished = threading.Event()

        def desk():
            # The dashboard, in a thread of its own: the run stays on the main thread,
            # where it installs its stop handler (signals work only there, on Windows too).
            deadline = time.monotonic() + 30
            while not finished.is_set() and time.monotonic() < deadline:
                try:
                    status = json.loads(status_path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    status = {}
                prompt = status.get("prompt")
                if prompt and prompt["id"] not in [p["id"] for p in seen]:
                    seen.append({**prompt, "answers": status.get("answers")})
                    answer_prompt(
                        tmp_path, status, {"prompt": prompt["id"], **replies[prompt["kind"]]}
                    )
                time.sleep(0.02)

        helper = threading.Thread(target=desk, daemon=True)
        helper.start()
        try:
            code = main(
                [
                    "run",
                    "--mode",
                    "measure",
                    "--rig",
                    str(rig_file),
                    "--measure",
                    "fake.volume",
                    "--measure-input",
                    "fake.volume.trains=2",
                    "--measure-status",
                    str(status_path),
                    "--measure-answers",
                    str(answers),
                    "--measure-out",
                    str(tmp_path / "out"),
                ]
            )
        finally:
            finished.set()
            helper.join(5)
        assert code == 0, capsys.readouterr()
        assert all(p["answers"] == "dashboard" for p in seen)
        # The declared number was not asked; the yes and the reading were.
        assert [p["key"] for p in seen] == ["fake.volume.arm", "fake.volume.volume_ml"]
        final = json.loads(status_path.read_text(encoding="utf-8"))
        assert final["prompt"] is None and final["jobs"][0]["state"] == "passed"
        assert final["jobs"][0]["summary"] == "0.75 mL per train"

    def test_answers_without_a_status_file_are_refused(self, tmp_path, monkeypatch, capsys):
        from alhazen.cli.main import main

        monkeypatch.chdir(tmp_path)
        rig_file = tmp_path / "rig-bench.yaml"
        rig_file.write_text(
            "monitor: {width_px: 1920, height_px: 1080, width_cm: 52.0, distance_cm: 57.0, "
            "refresh_rate_hz: 60.0}\ndata_root: data\n",
            encoding="utf-8",
        )
        code = main(
            [
                "run",
                "--mode",
                "measure",
                "--rig",
                str(rig_file),
                "--measure",
                "monitor.refresh",
                "--measure-answers",
                "a.json",
            ]
        )
        assert code == 2
        assert "--measure-answers needs --measure-status" in capsys.readouterr().err


class TestTheRunPage:
    PROJECT = {
        "name": "booth-exp",
        "capabilities": ["measure-answers"],
        "measurements": TestParametersInAdvance.CATALOG,
    }

    def launch(self, **fields):
        from alhazen.cli.workspace import Launch

        return Launch(project="p", mode="measure", measurements=["reward.volume"], **fields)

    def test_an_older_alhazen_is_not_sent_parameters_or_dashboard_answers(self):
        from alhazen.cli.workspace import check_measure_options

        older = {**self.PROJECT, "capabilities": ["experimenter"]}
        check_measure_options(older, self.launch())  # nothing asked of it: fine
        with pytest.raises(ValueError, match="update its alhazen"):
            check_measure_options(older, self.launch(measure_answers="dashboard"))
        with pytest.raises(ValueError, match="update its alhazen"):
            check_measure_options(older, self.launch(measure_inputs={"reward.volume.trains": "2"}))

    def test_parameters_are_checked_against_the_projects_catalog(self):
        from alhazen.cli.workspace import check_measure_options

        check_measure_options(
            self.PROJECT,
            self.launch(measure_answers="dashboard", measure_inputs={"reward.volume.trains": "2"}),
        )
        with pytest.raises(ValueError, match="takes no parameter 'volume_ml'"):
            check_measure_options(
                self.PROJECT, self.launch(measure_inputs={"reward.volume.volume_ml": "1"})
            )
        with pytest.raises(ValueError, match="at the rig or on the dashboard"):
            check_measure_options(self.PROJECT, self.launch(measure_answers="phone"))

    def test_an_answer_goes_to_the_active_run_only(self, tmp_path):
        from alhazen.cli.workspace import Workspace

        workspace = Workspace.__new__(Workspace)
        workspace.lock = threading.RLock()
        workspace.directory = tmp_path
        workspace.active = "run1"
        run_dir = tmp_path / "runs" / "run1"
        run_dir.mkdir(parents=True)
        (run_dir / "measure-status.json").write_text(
            json.dumps({"answers": "dashboard", "prompt": {"id": "p1", "kind": "number"}}),
            encoding="utf-8",
        )
        workspace.answer_measurement({"run": "run1", "prompt": "p1", "value": "2"})
        assert read_answer(run_dir / ANSWERS)["value"] == "2"
        workspace.rig_measure = type("R", (), {"answer": staticmethod(_refuse)})()
        with pytest.raises(ValueError, match="no longer running"):
            workspace.answer_measurement({"run": "other", "prompt": "p1", "value": "2"})


def _refuse(_key, _body):
    raise ValueError("This measurement is no longer running")
