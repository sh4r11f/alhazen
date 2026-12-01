"""A reward hardware fault forces the line safe, is never recorded as "no
fluid", and stops every further reward until the operator resets it.

- NidaqReward, on a fake ``nidaqmx``: a fault after the write that starts
  generation writes 0 V in a fresh task and raises RewardUncertainError; a
  fault before it stays RewardError; ``close`` writes 0 V once.
- QueuedReward: an uncertain failure latches the queue — waiting jobs are
  cancelled without the device being called, new ones refused, and only
  ``reset_fault`` clears it. A plain RewardError does not latch.
- In a session: the row names the fault as a system fault and is saved, the
  session pauses with the reward line's own heading, and the pause menu's
  reward row is the reset.
- The fluid totals are a lower bound once a delivery is uncertain.
"""

from __future__ import annotations

import csv
import json
import logging
import sys
import threading
import types
from typing import Any

import pytest
from tests.unit.test_subject_kind import (
    JUICE,
    LAB_LINE,
    PLAN,
    OutcomeTask,
    build,
    card,
    events,
    human,
    monkey,
    rows,
)

from alhazen import RewardPulses
from alhazen.config.models import RewardHwConfig
from alhazen.core.trial import (
    CANCELLED_BY_LINE_FAULT,
    FAULT_REWARD_LINE,
    RewardRequest,
)
from alhazen.devices.reward import NidaqReward, QueuedReward, RewardFaultLatch
from alhazen.errors import RewardError, RewardLatchedError, RewardUncertainError
from alhazen.live_monitor.juice import juice_payload, juice_totals
from alhazen.session.pause import REWARD_FAULT_RESET_ROW
from alhazen.session.runner import (
    REWARD_FAULT_QUIT,
    REWARD_FAULT_UNATTENDED,
    REWARD_LINE_FAULT_HEADING,
)

LINE = RewardHwConfig(backend="nidaq", device="Dev1", channel="ao0", voltage=5.0)
DROP = RewardPulses(n_pulses=1, pulse_ms=20, inter_pulse_ms=0)


class DaqError(Exception):
    pass


class FaultyDaq:
    """A fake ``nidaqmx`` whose tasks fail where a test says.

    ``fail`` maps a step — ``"timing"`` (before generation), ``"write"``,
    ``"wait"`` (after it), ``"zero"`` (the safe write) — to the exception to
    raise there; ``fail_trains`` limits train faults to those train numbers
    (1-based; None is every train). ``hold`` keeps a train's wait blocked
    until ``release`` is set, so a test can queue behind it. ``calls`` is
    every operation in order, as (task number, operation, detail).
    """

    def __init__(self) -> None:
        self.fail: dict[str, BaseException] = {}
        self.fail_trains: set[int] | None = None
        self.hold = False
        self.release = threading.Event()
        self.waiting = threading.Event()
        self.calls: list[tuple[int, str, Any]] = []
        self.n_tasks = 0
        self.n_trains = 0

    def ops(self, name: str) -> list[tuple[int, str, Any]]:
        return [call for call in self.calls if call[1] == name]

    def trains(self) -> list[tuple[int, str, Any]]:
        return [call for call in self.ops("write") if call[2] != [0.0]]

    def zero_writes(self) -> list[tuple[int, str, Any]]:
        return [call for call in self.ops("write") if call[2] == [0.0]]


class FaultyTask:
    def __init__(self, daq: FaultyDaq) -> None:
        self._daq = daq
        daq.n_tasks += 1
        self._n = daq.n_tasks
        self._train: int | None = None
        outer = self

        class _Channels:
            def add_ao_voltage_chan(self, name, min_val, max_val, units):
                daq.calls.append((outer._n, "channel", name))

        class _Timing:
            def cfg_samp_clk_timing(self, rate, sample_mode, samps_per_chan):
                daq.n_trains += 1
                outer._train = daq.n_trains
                daq.calls.append((outer._n, "timing", samps_per_chan))
                outer._maybe_fail("timing")

        self.ao_channels = _Channels()
        self.timing = _Timing()

    def _maybe_fail(self, step: str) -> None:
        error = self._daq.fail.get(step)
        if error is None:
            return
        trains = self._daq.fail_trains
        if step != "zero" and trains is not None and self._train not in trains:
            return
        raise error

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self._daq.calls.append((self._n, "closed", None))
        return False

    def write(self, data, auto_start=False):
        if isinstance(data, (int, float)):
            self._daq.calls.append((self._n, "write", [float(data)]))
            self._maybe_fail("zero")
            return
        self._daq.calls.append((self._n, "write", "train"))
        self._maybe_fail("write")

    def wait_until_done(self, timeout):
        self._daq.calls.append((self._n, "wait", None))
        if self._daq.hold:
            self._daq.waiting.set()
            assert self._daq.release.wait(5.0), "the test never released the train"
        self._maybe_fail("wait")

    def stop(self):
        self._daq.calls.append((self._n, "stop", None))


@pytest.fixture
def ni(monkeypatch) -> FaultyDaq:
    daq = FaultyDaq()
    module = types.ModuleType("nidaqmx")
    constants = types.ModuleType("nidaqmx.constants")
    constants.AcquisitionType = types.SimpleNamespace(FINITE="FINITE")  # type: ignore[attr-defined]
    constants.VoltageUnits = types.SimpleNamespace(VOLTS="VOLTS")  # type: ignore[attr-defined]
    module.Task = lambda: FaultyTask(daq)  # type: ignore[attr-defined]
    module.DaqError = DaqError  # type: ignore[attr-defined]
    module.constants = constants  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "nidaqmx", module)
    monkeypatch.setitem(sys.modules, "nidaqmx.constants", constants)
    return daq


def request(reason: str = "hold", frame: int = 0) -> RewardRequest:
    return RewardRequest(pulses=DROP, reason=reason, frame=frame)


# ----------------------------------------------------------------------
# NidaqReward
# ----------------------------------------------------------------------


class TestNidaqFaults:
    def test_a_fault_after_the_write_forces_0v_and_is_uncertain(self, ni, caplog):
        ni.fail["wait"] = DaqError("wait failed")
        device = NidaqReward(LINE)
        with caplog.at_level(logging.INFO), pytest.raises(RewardUncertainError) as raised:
            device.deliver(DROP)

        assert raised.value.safe_write_succeeded is True
        assert "may have started" in str(raised.value)
        assert "commanded to 0 V" in str(raised.value)
        # The train's task was released, then a FRESH task on the SAME
        # channel wrote 0 V.
        assert ni.calls == [
            (1, "channel", "Dev1/ao0"),
            (1, "timing", ni.calls[1][2]),
            (1, "write", "train"),
            (1, "wait", None),
            (1, "closed", None),
            (2, "channel", "Dev1/ao0"),
            (2, "write", [0.0]),
            (2, "closed", None),
        ]
        assert "forced to 0 V after a fault during a reward train" in caplog.text

    def test_a_fault_inside_the_starting_write_is_uncertain_too(self, ni):
        # A write that raises may already have started the train.
        ni.fail["write"] = DaqError("write failed")
        with pytest.raises(RewardUncertainError):
            NidaqReward(LINE).deliver(DROP)
        assert len(ni.zero_writes()) == 1

    def test_a_failed_safe_write_is_said_and_logged(self, ni, caplog):
        ni.fail["wait"] = DaqError("wait failed")
        ni.fail["zero"] = DaqError("device gone")
        with caplog.at_level(logging.ERROR), pytest.raises(RewardUncertainError) as raised:
            NidaqReward(LINE).deliver(DROP)
        assert raised.value.safe_write_succeeded is False
        assert "safe write FAILED" in str(raised.value)
        assert "the 0 V safe write" in caplog.text and "FAILED" in caplog.text
        # The original fault is still the cause, not the safe write's.
        assert isinstance(raised.value.__cause__, DaqError)
        assert "wait failed" in str(raised.value.__cause__)

    @pytest.mark.parametrize("interrupt", [KeyboardInterrupt(), SystemExit(1), ValueError("bug")])
    def test_any_exception_after_the_start_takes_the_safe_write(self, ni, interrupt):
        ni.fail["wait"] = interrupt
        with pytest.raises(RewardUncertainError) as raised:
            NidaqReward(LINE).deliver(DROP)
        assert raised.value.__cause__ is interrupt
        assert len(ni.zero_writes()) == 1

    def test_a_fault_before_the_start_stays_a_plain_reward_error(self, ni):
        ni.fail["timing"] = DaqError("bad clock")
        with pytest.raises(RewardError) as raised:
            NidaqReward(LINE).deliver(DROP)
        assert not isinstance(raised.value, RewardUncertainError)
        assert ni.trains() == []  # the train was never written
        assert len(ni.zero_writes()) == 1  # and the line is commanded to 0 V anyway

    def test_a_clean_delivery_writes_no_extra_zero(self, ni):
        NidaqReward(LINE).deliver(DROP)
        assert ni.zero_writes() == []
        assert [call[1] for call in ni.calls] == [
            "channel",
            "timing",
            "write",
            "wait",
            "stop",
            "closed",
        ]

    def test_close_forces_the_line_to_0v_once(self, ni, caplog):
        device = NidaqReward(LINE)
        with caplog.at_level(logging.INFO):
            device.close()
            device.close()
        assert ni.calls == [(1, "channel", "Dev1/ao0"), (1, "write", [0.0]), (1, "closed", None)]
        assert "forced to 0 V at close" in caplog.text

    def test_close_never_raises_when_the_write_fails(self, ni, caplog):
        ni.fail["zero"] = DaqError("device gone")
        with caplog.at_level(logging.ERROR):
            NidaqReward(LINE).close()
        assert "safe write at close FAILED" in caplog.text


# ----------------------------------------------------------------------
# QueuedReward
# ----------------------------------------------------------------------


@pytest.fixture
def queued_ni(ni):
    wrapper = QueuedReward(NidaqReward(LINE))
    yield wrapper, ni
    ni.release.set()
    wrapper.close()


class TestTheOutputCommandIsTimed:
    """The NI-DAQ backend reads the clock either side of the write that
    starts the train, which is what gives a delivery its hardware times
    (review 5.5): of the output command, never of pump flow."""

    def test_a_train_has_a_start_and_an_end_bracket(self, queued_ni):
        import threading

        from alhazen.devices.reward import TIMING_OUTPUT_COMMAND, reward_trace

        wrapper, ni = queued_ni
        pulses = request().pulses
        train_s = pulses.n_pulses * (pulses.pulse_ms + pulses.inter_pulse_ms) / 1000.0
        # The fake's wait returns when released: after the train's length,
        # as a device that played it would.
        ni.hold = True
        threading.Timer(train_s + 0.05, ni.release.set).start()
        wrapper.deliver(pulses)
        timing = reward_trace(wrapper).timing
        start, end = timing["hardware_start"], timing["hardware_end"]
        assert timing["hardware_timing_note"] is None
        assert start["source"] == end["source"] == TIMING_OUTPUT_COMMAND
        assert timing["dispatched"] <= start["not_before"] <= start["not_after"]
        assert start["not_after"] <= end["not_after"] <= timing["returned"]
        assert end["not_before"] == pytest.approx(start["not_before"] + train_s, abs=0.002)
        assert end["not_before"] <= end["not_after"]

    def test_a_device_done_before_the_train_could_end_claims_no_end(self, queued_ni):
        from alhazen.devices.reward import reward_trace

        wrapper, ni = queued_ni  # this fake's wait returns at once
        wrapper.deliver(request().pulses)
        timing = reward_trace(wrapper).timing
        assert timing["hardware_start"] is not None and timing["hardware_end"] is None
        assert "before the train could end" in timing["hardware_timing_note"]
        assert not wrapper.latched

    def test_a_fault_after_the_start_keeps_the_start_and_claims_no_end(self, queued_ni):
        from alhazen.devices.reward import reward_trace
        from alhazen.errors import RewardUncertainError

        wrapper, ni = queued_ni
        ni.fail["wait"] = DaqError("wait failed")
        with pytest.raises(RewardUncertainError):
            wrapper.deliver(request().pulses)
        timing = reward_trace(wrapper).timing
        assert timing["hardware_start"] is not None and timing["hardware_end"] is None


class TestTheLatch:
    def test_a_post_start_fault_latches_cancels_the_queue_and_refuses_new_jobs(self, queued_ni):
        wrapper, ni = queued_ni
        ni.fail["wait"] = DaqError("wait failed")
        ni.hold = True
        assert isinstance(wrapper, RewardFaultLatch)
        assert wrapper.latched is False and wrapper.fault is None

        wrapper.submit(request("first"))
        assert ni.waiting.wait(5.0)  # the first train is on the line
        wrapper.submit(request("second"))  # queued behind it
        ni.release.set()  # the first train's wait now fails
        wrapper.wait_idle()

        assert wrapper.latched is True
        assert "RewardUncertainError" in wrapper.fault
        first, second = wrapper.completed()
        assert first.request.reason == "first"
        assert first.uncertain is True and first.cancelled_by is None
        assert (second.request, second.cancelled_by) == (request("second"), "reward line faulted")
        assert second.error is None and second.uncertain is False
        # Its id, and no hardware times: it never reached the device.
        assert second.request_id == "rw000002" and second.timing["dispatched"] is None
        assert CANCELLED_BY_LINE_FAULT == "reward line faulted"
        # One train reached the device, then the 0 V write: the second job
        # never did.
        assert len(ni.trains()) == 1
        assert len(ni.zero_writes()) == 1
        calls_at_latch = list(ni.calls)

        # A new mid-trial job completes at once as cancelled...
        assert wrapper.submit(request("third")) == 0
        (third,) = wrapper.completed()
        assert (third.request, third.cancelled_by) == (request("third"), "reward line faulted")
        assert third.request_id == "rw000003" and third.timing["dispatched"] is None
        # ...and a synchronous one (the end-of-trial pay, a manual reward) is
        # refused; none of them touches the hardware.
        with pytest.raises(RewardLatchedError, match="cancelled: reward line faulted"):
            wrapper.deliver(DROP)
        with pytest.raises(RewardLatchedError, match="cancelled: reward line faulted"):
            wrapper.deliver_manual(DROP)
        wrapper.wait_idle()
        assert ni.calls == calls_at_latch

    def test_only_the_reset_unlatches(self, queued_ni, caplog):
        wrapper, ni = queued_ni
        ni.fail["wait"] = DaqError("wait failed")
        with pytest.raises(RewardUncertainError):
            wrapper.deliver(DROP)
        assert wrapper.latched is True

        ni.fail.clear()  # the hardware is fine again; the latch stays
        with pytest.raises(RewardLatchedError):
            wrapper.deliver(DROP)
        assert len(ni.trains()) == 1

        with caplog.at_level(logging.WARNING):
            assert wrapper.reset_fault() is True
        assert "reward fault latch RESET by the operator" in caplog.text
        assert wrapper.latched is False and wrapper.fault is None
        assert wrapper.reset_fault() is False  # nothing left to clear

        wrapper.deliver(DROP)
        wrapper.submit(request("after"))
        wrapper.wait_idle()
        assert len(ni.trains()) == 3
        (done,) = wrapper.completed()
        assert done.error is None and done.cancelled_by is None

    def test_a_synchronous_job_waiting_behind_the_fault_is_released_refused(self, queued_ni):
        wrapper, ni = queued_ni
        ni.fail["wait"] = DaqError("wait failed")
        ni.hold = True
        wrapper.submit(request("first"))
        assert ni.waiting.wait(5.0)
        outcome: list[BaseException | None] = []

        def pay() -> None:
            try:
                wrapper.deliver(DROP)
                outcome.append(None)
            except BaseException as error:
                outcome.append(error)

        thread = threading.Thread(target=pay)
        thread.start()
        while wrapper._outstanding < 2:  # the pay has joined the queue
            threading.Event().wait(0.001)
        ni.release.set()
        thread.join(5.0)
        assert not thread.is_alive()
        assert isinstance(outcome[0], RewardLatchedError)
        assert len(ni.trains()) == 1

    def test_a_fault_before_the_start_does_not_latch(self, queued_ni):
        wrapper, ni = queued_ni
        ni.fail["timing"] = DaqError("bad clock")
        ni.fail_trains = {1}
        wrapper.submit(request("first"))
        wrapper.submit(request("second"))
        wrapper.wait_idle()

        first, second = wrapper.completed()
        assert first.error is not None and first.error.startswith("RewardError")
        assert first.uncertain is False
        assert second.error is None and second.cancelled_by is None
        assert wrapper.latched is False
        assert len(ni.trains()) == 1  # the second job was delivered

    def test_an_uncertain_fault_from_any_backend_latches(self):
        class Datapixx:
            def __init__(self) -> None:
                self.calls = 0

            def deliver(self, pulses: RewardPulses) -> None:
                self.calls += 1
                raise RewardUncertainError("the gate was not confirmed at rest")

            def close(self) -> None:
                return

        device = Datapixx()
        wrapper = QueuedReward(device)
        try:
            with pytest.raises(RewardUncertainError):
                wrapper.deliver(DROP)
            with pytest.raises(RewardLatchedError):
                wrapper.deliver(DROP)
            assert wrapper.latched is True and device.calls == 1
        finally:
            wrapper.close()


# ----------------------------------------------------------------------
# In a session
# ----------------------------------------------------------------------


def attended(runner, choices: list[str], menus: list) -> None:
    """Put somebody at the rig: the pause strategy the builder wires only for
    a rendering display, answering each menu from ``choices`` in order."""
    answers = iter(choices)

    def on_pause(menu) -> str:
        menus.append(menu)
        return next(answers, "resume")

    runner._pauses._on_pause = on_pause
    runner._on_pause_attended = True


class TestInASession:
    def test_the_fault_pauses_the_session_and_the_row_is_a_system_fault(self, tmp_path, ni):
        ni.fail["wait"] = DaqError("wait failed")
        ni.fail_trains = {1}  # the first HIT's pay faults after it started
        runner = build(tmp_path, OutcomeTask(monkey()), LINE)
        menus: list = []
        # First pause: resume without resetting. It must come back. Then R
        # (the reset), then resume.
        attended(runner, ["resume", "manual_reward", "resume"], menus)
        runner.run()

        written = rows(tmp_path)
        # Behavioural data is all there, and the outcome is the subject's.
        assert [row["outcome"] for row in written] == PLAN
        first = written[0]
        assert first["fault"] == FAULT_REWARD_LINE == "reward_line_faulted"
        assert "RewardUncertainError" in first["fault_detail"]
        assert first["rewarded"] == ""  # unknown: neither True nor False
        assert all(row["fault"] != FAULT_REWARD_LINE for row in written[1:])

        # The operator saw it at once, and the pause came back until the
        # reset; the menu after the reset offers a reward again, so R never
        # delivers under a row that says "reset".
        assert len(menus) == 3
        for menu in menus:
            assert menu.title.startswith("REWARD LINE FAULTED")
        assert REWARD_FAULT_RESET_ROW in menus[0].render()
        assert REWARD_FAULT_RESET_ROW in menus[1].render()
        assert REWARD_FAULT_RESET_ROW not in menus[2].render()
        assert "deliver one reward" in menus[2].render()
        assert menus[0].title.startswith(REWARD_LINE_FAULT_HEADING)

        (latched,) = events(tmp_path, "REWARD_FAULT_LATCHED")
        assert latched["trial_index"] == "1"
        (reset,) = events(tmp_path, "REWARD_FAULT_RESET")
        assert "RewardUncertainError" in json.loads(reset["payload_json"])["fault"]
        # The reset delivered nothing: no manual REWARD.
        assert not [
            e for e in events(tmp_path, "REWARD") if json.loads(e["payload_json"]).get("manual")
        ]
        (failed,) = events(tmp_path, "REWARD_FAILED")
        payload = json.loads(failed["payload_json"])
        assert payload["uncertain"] is True
        assert payload["pulses"]["n_pulses"] == JUICE.n_pulses
        # After the reset the remaining HITs were paid.
        assert len(ni.trains()) == PLAN.count("HIT")

        delivered = card(tmp_path)["reward"]["delivered"]
        assert delivered["lower_bound"] is True
        assert delivered["deliveries"] == PLAN.count("HIT") - 1
        assert delivered["uncertain"]["deliveries"] == 1
        assert delivered["uncertain"]["pulses"] == JUICE.n_pulses

    def test_with_nobody_to_reset_it_the_session_ends_with_its_data_saved(self, tmp_path, ni):
        ni.fail["wait"] = DaqError("wait failed")
        ni.fail_trains = {1}
        runner = build(tmp_path, OutcomeTask(monkey()), LINE)  # unattended: nobody resets
        runner.run()

        written = rows(tmp_path)
        assert [row["outcome"] for row in written] == PLAN[:1]
        assert written[0]["fault"] == FAULT_REWARD_LINE
        assert len(ni.trains()) == 1  # only the one that faulted
        assert len(events(tmp_path, "REWARD_FAULT_LATCHED")) == 1
        assert events(tmp_path, "REWARD_FAULT_RESET") == []
        session = card(tmp_path)
        assert session["reward"]["delivered"]["lower_bound"] is True
        # Not "complete": the plan was not run to its end.
        assert session["status"] == "stopped"
        assert session["status_reason"] == REWARD_FAULT_UNATTENDED

    def test_resuming_without_a_reset_delivers_nothing_and_pauses_again(self, tmp_path, ni):
        ni.fail["wait"] = DaqError("wait failed")
        ni.fail_trains = {1}
        runner = build(tmp_path, OutcomeTask(monkey()), LINE)
        menus: list = []
        attended(runner, ["resume", "resume", "resume", "quit"], menus)
        runner.run()

        assert len(menus) == 4
        assert len(rows(tmp_path)) == 1  # no trial ran on the faulted line
        assert len(ni.trains()) == 1
        session = card(tmp_path)
        assert session["status"] == "stopped"
        assert session["status_reason"] == REWARD_FAULT_QUIT

    def test_a_quit_at_the_first_reward_fault_pause_is_stopped_with_that_reason(self, tmp_path, ni):
        ni.fail["wait"] = DaqError("wait failed")
        ni.fail_trains = {1}
        runner = build(tmp_path, OutcomeTask(monkey()), LINE)
        attended(runner, ["quit"], [])
        runner.run()

        session = card(tmp_path)
        assert session["status"] == "stopped"
        assert session["status_reason"] == REWARD_FAULT_QUIT

    def test_a_reward_that_faults_inside_a_pause_is_latched_on_record_then_reset(
        self, tmp_path, ni
    ):
        """The row acts as what it said: the press that faulted asked for a
        reward, the menu then offers the reset, and the latch is on record
        before its reset although no trial ran in between."""
        ni.fail["timing"] = DaqError("bad clock")
        ni.fail_trains = {1}  # a pre-start failure: the ordinary pump pause
        runner = build(tmp_path, OutcomeTask(monkey()), LINE)
        menus: list = []

        def on_pause(menu) -> str:
            menus.append(menu)
            if len(menus) == 1:
                # The manual reward asked for here faults after it started.
                ni.fail.clear()
                ni.fail["wait"] = DaqError("wait failed")
                ni.fail_trains = {ni.n_trains + 1}
                return "manual_reward"
            return "manual_reward" if len(menus) == 2 else "resume"

        runner._pauses._on_pause = on_pause
        runner._on_pause_attended = True
        runner.run()

        assert REWARD_FAULT_RESET_ROW not in menus[0].render()
        assert REWARD_FAULT_RESET_ROW in menus[1].render()  # after the fault
        assert REWARD_FAULT_RESET_ROW not in menus[2].render()  # after the reset
        with next(tmp_path.rglob("*_events.csv")).open(newline="") as f:
            names = [row["event"] for row in csv.DictReader(f)]
        latch = [n for n in names if n in ("REWARD_FAULT_LATCHED", "REWARD_FAULT_RESET")]
        assert latch == ["REWARD_FAULT_LATCHED", "REWARD_FAULT_RESET"]
        manual = [
            json.loads(e["payload_json"])
            for e in events(tmp_path, "REWARD_FAILED")
            if json.loads(e["payload_json"]).get("manual")
        ]
        assert [m["uncertain"] for m in manual] == [True]
        assert manual[0]["pulses"]["n_pulses"] == JUICE.n_pulses
        assert [row["outcome"] for row in rows(tmp_path)] == PLAN

    def test_the_same_fault_latching_again_after_a_reset_is_recorded_again(self, tmp_path, ni):
        """Reset, then a reward that hits the same fault in the same pause:
        two latches and two resets on record, in order."""
        ni.fail["timing"] = DaqError("bad clock")
        ni.fail_trains = {1}  # a pre-start failure: the ordinary pump pause
        runner = build(tmp_path, OutcomeTask(monkey()), LINE)
        presses = 0

        def on_pause(menu) -> str:
            nonlocal presses
            presses += 1
            if presses in (1, 3):
                # The reward asked for here faults after it started, the
                # same way both times.
                ni.fail.clear()
                ni.fail["wait"] = DaqError("wait failed")
                ni.fail_trains = {ni.n_trains + 1}
            return "manual_reward" if presses <= 4 else "resume"

        runner._pauses._on_pause = on_pause
        runner._on_pause_attended = True
        runner.run()

        with next(tmp_path.rglob("*_events.csv")).open(newline="") as f:
            names = [row["event"] for row in csv.DictReader(f)]
        latch = [n for n in names if n in ("REWARD_FAULT_LATCHED", "REWARD_FAULT_RESET")]
        assert latch == ["REWARD_FAULT_LATCHED", "REWARD_FAULT_RESET"] * 2

    def test_the_latch_and_its_reset_are_journalled_as_they_happen(self, tmp_path, ni):
        from alhazen.data.journal import find_journal, read_journal

        ni.fail["wait"] = DaqError("wait failed")
        ni.fail_trains = {1}
        runner = build(tmp_path, OutcomeTask(monkey()), LINE)
        seen: list[list[str]] = []

        def on_pause(menu) -> str:
            # Read at the pause screen, before any commit a resume brings.
            (journal,) = {find_journal(p.parent) for p in tmp_path.rglob("session.json")}
            seen.append([e["event"] for e in read_journal(journal).events if "FAULT" in e["event"]])
            return "manual_reward" if len(seen) == 1 else "resume"

        runner._pauses._on_pause = on_pause
        runner._on_pause_attended = True
        runner.run()

        assert seen[0] == ["REWARD_FAULT_LATCHED"]
        assert seen[1] == ["REWARD_FAULT_LATCHED", "REWARD_FAULT_RESET"]

    def test_a_pre_start_fault_takes_the_ordinary_pump_pause_and_does_not_latch(self, tmp_path, ni):
        ni.fail["timing"] = DaqError("bad clock")
        ni.fail_trains = {1}
        runner = build(tmp_path, OutcomeTask(monkey()), LINE)
        menus: list = []
        attended(runner, ["resume"], menus)
        runner.run()

        assert [menu.title for menu in menus][0].startswith("REWARD FAILURE")
        assert len(menus) == 1
        written = rows(tmp_path)
        assert written[0]["rewarded"] == "False"
        assert all(row["fault"] != FAULT_REWARD_LINE for row in written)
        assert events(tmp_path, "REWARD_FAULT_LATCHED") == []
        assert len(ni.trains()) == PLAN.count("HIT") - 1

    def test_a_human_session_never_constructs_a_dispenser(self, tmp_path, ni):
        runner = build(tmp_path, OutcomeTask(human()), LAB_LINE)
        assert runner._reward is None
        assert runner._reward_latch is None
        runner.run()
        assert ni.calls == []  # not a train, not a 0 V write, not a task


# ----------------------------------------------------------------------
# Fluid totals
# ----------------------------------------------------------------------


def event(name: str, trial: int, **payload: Any) -> dict[str, Any]:
    return {"event": name, "trial_index": trial, "payload_json": json.dumps(payload)}


PAID = {"n_pulses": 2, "pulse_ms": 40}


class TestFluidTotals:
    EVENTS = [
        event("REWARD", 1, outcome="HIT", pulses=PAID),
        event("REWARD_FAILED", 2, outcome="HIT", error="x", uncertain=True, pulses=PAID),
        event("REWARD_FAILED", 3, outcome="HIT", error="x", uncertain=False, pulses=PAID),
        event("REWARD", 4, outcome="HIT", pulses=PAID),
    ]

    def test_the_total_is_a_lower_bound_with_the_uncertain_amount_beside_it(self):
        totals = juice_totals(self.EVENTS, {40: 10.0})
        assert totals["volume_ul"] == 40.0  # the two that completed
        assert totals["lower_bound"] is True
        assert totals["failed"] == 2
        assert totals["uncertain"] == {
            "deliveries": 1,
            "pulses": 2,
            "open_ms": 80,
            "volume_ul": 20.0,
        }

    def test_without_an_uncertain_delivery_the_total_is_not_qualified(self):
        totals = juice_totals([self.EVENTS[0], self.EVENTS[2]], {40: 10.0})
        assert totals["lower_bound"] is False
        assert totals["uncertain"]["deliveries"] == 0

    def test_an_old_event_without_its_train_is_counted_with_an_unknown_amount(self):
        totals = juice_totals([event("REWARD_FAILED", 1, error="x", uncertain=True)], {40: 10.0})
        assert totals["lower_bound"] is True
        assert totals["uncertain"] == {
            "deliveries": 1,
            "pulses": None,
            "open_ms": None,
            "volume_ul": None,
        }

    def test_the_live_monitor_says_at_least_and_how_much_is_unknown(self):
        stats = {s["label"]: s["value"] for s in juice_payload(self.EVENTS, {40: 10.0})["stats"]}
        assert stats["total (lower bound)"] == "≥ 40.0 µL"
        assert stats["uncertain"] == "1 (20.0 µL commanded, amount unknown)"
        assert "total" not in stats
