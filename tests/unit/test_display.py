"""Screen geometry and frame QA mechanics."""

from __future__ import annotations

import logging
import math
import re
import types

import pytest

from alhazen.config.models import FrameQAConfig, MonitorConfig
from alhazen.data.percents import threshold_percent
from alhazen.display import simulated
from alhazen.display.backend import opened_display
from alhazen.display.frames import FrameMonitor
from alhazen.display.screen import Screen, within_radius
from alhazen.display.simulated import _SPIN_MARGIN_S, SimulatedDisplay, _wait_until
from alhazen.errors import DisplayError, FrameQAError
from alhazen.testing import FakeClock, FakeDisplay


@pytest.mark.parametrize("fail", [False, True])
def test_opened_display_lifecycle(fail):
    display = FakeDisplay(FakeClock())
    display.close()

    def use_display():
        with opened_display(display) as opened:
            assert opened is display
            assert not display.closed
            if fail:
                raise ValueError("drawing failed")

    if fail:
        with pytest.raises(ValueError, match="drawing failed"):
            use_display()
    else:
        use_display()
    assert display.closed


def test_opened_display_does_not_close_when_open_fails(monkeypatch):
    display = FakeDisplay(FakeClock())

    def fail_open():
        raise ValueError("opening failed")

    monkeypatch.setattr(display, "open", fail_open)
    with pytest.raises(ValueError, match="opening failed"), opened_display(display):
        pytest.fail("must not yield after opening fails")
    assert not display.closed


class TestScreen:
    def setup_method(self):
        self.screen = Screen.from_monitor(
            MonitorConfig(
                width_px=1920,
                height_px=1080,
                width_cm=60.0,
                distance_cm=60.0,
                refresh_rate_hz=60.0,
            )
        )

    def test_px2deg_is_exact_inverse_of_deg2px(self):
        # The invariant that keeps recorded positions honest: whatever model
        # places a stimulus must read positions back identically.
        for deg in (0.0, 0.5, 3.7, 15.0, -8.2):
            assert self.screen.px2deg(self.screen.deg2px(deg)) == pytest.approx(deg)

    def test_px_per_deg_magnitude(self):
        # 60 cm distance, 32 px/cm: 1 dva ~ 60*tan(1 deg)*32 ~ 33.5 px.
        assert self.screen.px_per_deg == pytest.approx(33.5, abs=0.1)

    def test_screen_centered_roundtrip_and_y_flip(self):
        cx, cy = self.screen.screen_to_centered(960.0, 540.0)
        assert (cx, cy) == (0.0, 0.0)
        # Screen y grows down; centered y grows up.
        _, top = self.screen.screen_to_centered(960.0, 0.0)
        assert top == 540.0
        sx, sy = self.screen.centered_to_screen(-100.0, 200.0)
        assert self.screen.screen_to_centered(sx, sy) == (-100.0, 200.0)

    def test_within_radius_boundary_inclusive(self):
        assert within_radius((3.0, 4.0), (0.0, 0.0), 5.0)
        assert not within_radius((3.0, 4.1), (0.0, 0.0), 5.0)


class TestFrameMonitor:
    def make(self, policy="warn", tolerance=0.5, budget=None, fraction=None):
        # A threshold is only passed under the policy that reads it: under
        # any other policy the config refuses it (TestFrameQAPolicyConfig).
        thresholds = {}
        if budget is not None:
            thresholds["max_dropped_per_trial"] = budget
        if fraction is not None:
            thresholds["max_dropped_fraction"] = fraction
        cfg = FrameQAConfig(policy=policy, count="late_flips", tolerance=tolerance, **thresholds)
        return FrameMonitor(cfg, refresh_rate_hz=100.0)  # expected 10 ms

    def test_first_flip_only_establishes_reference(self):
        monitor = self.make()
        monitor.start_trial(1)
        assert monitor.note_flip(5.0) is False
        assert monitor.records == []

    def test_detects_drop_beyond_tolerance(self):
        monitor = self.make(tolerance=0.5)
        monitor.start_trial(1)
        monitor.note_flip(0.0)
        assert monitor.note_flip(0.010) is False  # exactly one period
        assert monitor.note_flip(0.024) is False  # 14 ms < 15 ms threshold
        assert monitor.note_flip(0.040) is True  # 16 ms > threshold
        assert [r.dropped for r in monitor.records] == [False, False, True]

    def test_trial_gap_is_not_a_drop(self):
        monitor = self.make()
        monitor.start_trial(1)
        monitor.note_flip(0.0)
        monitor.note_flip(0.010)
        monitor.start_trial(2)  # long inter-trial gap follows
        assert monitor.note_flip(5.0) is False

    def test_abort_run_raises_only_past_budget(self):
        monitor = self.make(policy="abort_run", budget=1)
        monitor.start_trial(1)
        monitor.note_flip(0.0)
        assert monitor.note_flip(0.1) is True  # first drop: within budget
        with pytest.raises(FrameQAError):
            monitor.note_flip(0.2)

    def test_marks_trials_flag(self):
        assert self.make(policy="mark_trial").marks_trials
        assert self.make(policy="recycle_trial").marks_trials
        assert self.make(policy="abort_run").marks_trials
        assert not self.make(policy="warn").marks_trials
        assert not self.make(policy="log").marks_trials

    def test_end_trial_sums_the_trial_up(self):
        monitor = self.make()
        monitor.start_trial(4)
        monitor.note_flip(0.0)
        monitor.note_flip(0.010)
        monitor.note_flip(0.040)  # 30 ms: dropped, and the worst
        monitor.note_flip(0.050)
        summary = monitor.end_trial()
        assert (summary.trial_index, summary.n_frames, summary.n_dropped) == (4, 3, 1)
        assert summary.worst_interval_s == pytest.approx(0.030)
        assert summary.dropped_fraction == pytest.approx(1 / 3)
        assert not summary.recycle and summary.reason is None

    def test_recycle_trial_judges_the_fraction_at_the_end(self):
        """Ten percent of the trial's frames, not an absolute count: the
        same three drops recycle a 20-frame trial and pass a 300-frame one."""
        monitor = self.make(policy="recycle_trial", fraction=0.10)

        def run_trial(index, n_frames, drop_at):
            monitor.start_trial(index)
            t = 0.0
            monitor.note_flip(t)
            for frame in range(n_frames):
                t += 0.030 if frame in drop_at else 0.010
                monitor.note_flip(t)
            return monitor.end_trial()

        short = run_trial(1, 20, drop_at={3, 9, 15})
        assert short.recycle
        assert "3 of 20 frames dropped (15.0%)" in (short.reason or "")
        long = run_trial(2, 300, drop_at={3, 9, 15})
        assert not long.recycle
        # Exactly at the budget is not over it.
        at_budget = run_trial(3, 30, drop_at={3, 9, 15})
        assert not at_budget.recycle

    def test_a_display_that_recycles_every_trial_aborts_the_run(self):
        """Persistently bad timing would otherwise re-serve every condition
        forever, with a subject in the chin rest watching a block that never
        ends. The Nth recycle in a row names the display and stops."""
        cfg = FrameQAConfig(policy="recycle_trial", count="late_flips", max_consecutive_recycles=3)
        monitor = FrameMonitor(cfg, refresh_rate_hz=100.0)

        def bad_trial(index):
            monitor.start_trial(index)
            monitor.note_flip(0.0)
            monitor.note_flip(0.030)
            return monitor.end_trial()

        assert bad_trial(1).recycle and bad_trial(2).recycle
        with pytest.raises(FrameQAError, match="3 trials in a row recycled .* 100 Hz refresh"):
            bad_trial(3)

    def test_one_good_trial_resets_the_consecutive_count(self):
        cfg = FrameQAConfig(policy="recycle_trial", count="late_flips", max_consecutive_recycles=2)
        monitor = FrameMonitor(cfg, refresh_rate_hz=100.0)
        for index, intervals in enumerate(([0.030], [0.010, 0.010], [0.030], [0.010]), start=1):
            monitor.start_trial(index)
            t = 0.0
            monitor.note_flip(t)
            for interval in intervals:
                t += interval
                monitor.note_flip(t)
            monitor.end_trial()  # never reaches two in a row, so never raises

    def test_a_trial_that_did_not_complete_is_never_recycled(self):
        """The engine only replaces a COMPLETED outcome — a fixation break is
        already being re-served — so the monitor must not call one recycled
        either. It used to, which put "— trial recycled" in the log for
        trials nothing recycled."""
        monitor = self.make(policy="recycle_trial", fraction=0.10)
        monitor.start_trial(1)
        monitor.note_flip(0.0)
        monitor.note_flip(0.030)  # one frame, dropped: 100% of the trial
        summary = monitor.end_trial(completed=False)
        assert not summary.recycle
        assert summary.reason is None
        # The evidence still reaches the log: the display did drop a frame.
        assert summary.n_dropped == 1

    def test_trials_that_did_not_complete_never_reach_the_recycle_abort(self):
        """A run of fixation breaks on a display dropping the odd frame used
        to raise FrameQAError about a display that was fine, with not one
        DROPPED_FRAMES row in the data to back the claim."""
        cfg = FrameQAConfig(policy="recycle_trial", count="late_flips", max_consecutive_recycles=2)
        monitor = FrameMonitor(cfg, refresh_rate_hz=100.0)
        for index in range(1, 11):
            monitor.start_trial(index)
            monitor.note_flip(0.0)
            monitor.note_flip(0.030)
            assert not monitor.end_trial(completed=False).recycle

    def test_a_trial_that_did_not_complete_leaves_the_count_where_it_was(self):
        """Neither a recycle nor evidence the display recovered: two real
        recycles either side of a fixation break are still two in a row."""
        cfg = FrameQAConfig(policy="recycle_trial", count="late_flips", max_consecutive_recycles=2)
        monitor = FrameMonitor(cfg, refresh_rate_hz=100.0)

        def bad_trial(index, completed):
            monitor.start_trial(index)
            monitor.note_flip(0.0)
            monitor.note_flip(0.030)
            return monitor.end_trial(completed=completed)

        assert bad_trial(1, True).recycle
        assert not bad_trial(2, False).recycle
        with pytest.raises(FrameQAError, match="2 trials in a row recycled"):
            bad_trial(3, True)

    def test_the_last_trial_is_kept_for_the_rest_of_the_session(self):
        """The runner asks whether the display was failing while a subject's
        failures piled up. It reads the answer here rather than from a new
        trial-record column."""
        monitor = self.make(policy="warn")
        monitor.start_trial(3)
        monitor.note_flip(0.0)
        monitor.note_flip(0.030)
        summary = monitor.end_trial()

        assert monitor.last_trial is summary
        assert monitor.last_trial.trial_index == 3
        assert monitor.dropped_fraction_budget == FrameQAConfig().max_dropped_fraction

    def test_the_trial_that_aborted_the_run_is_still_the_one_on_record(self):
        cfg = FrameQAConfig(policy="recycle_trial", count="late_flips", max_consecutive_recycles=1)
        monitor = FrameMonitor(cfg, refresh_rate_hz=100.0)
        monitor.start_trial(4)
        monitor.note_flip(0.0)
        monitor.note_flip(0.030)
        with pytest.raises(FrameQAError):
            monitor.end_trial()

        assert monitor.last_trial is not None
        assert monitor.last_trial.trial_index == 4
        assert monitor.last_trial.recycle

    def test_recycle_is_never_the_verdict_under_other_policies(self):
        for policy in ("log", "warn", "mark_trial"):
            monitor = self.make(policy=policy)
            monitor.start_trial(1)
            monitor.note_flip(0.0)
            monitor.note_flip(0.5)  # one frame, dropped: 100% of the trial
            assert not monitor.end_trial().recycle

    def test_drops_reach_the_session_log_once_per_trial(self, caplog):
        """Per-frame lines are DEBUG; the trial's one-line summary is the
        WARNING. A log that is hundreds of identical per-frame warnings and
        nothing else is not a record of a session."""
        import logging

        monitor = self.make(policy="warn")
        monitor.start_trial(7)
        with caplog.at_level(logging.DEBUG, logger="alhazen.display.frames"):
            monitor.note_flip(0.0)
            monitor.note_flip(0.030)
            monitor.note_flip(0.060)
            monitor.end_trial()
        warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert len(warnings) == 1
        assert "trial 7: 2 of 2 frames dropped (100.0%), worst 30.0 ms" in warnings[0].message
        debug = [r for r in caplog.records if r.levelno == logging.DEBUG]
        assert len(debug) == 2

    def test_a_clean_trial_writes_no_summary_line(self, caplog):
        import logging

        monitor = self.make(policy="warn")
        monitor.start_trial(1)
        with caplog.at_level(logging.DEBUG, logger="alhazen.display.frames"):
            monitor.note_flip(0.0)
            monitor.note_flip(0.010)
            monitor.end_trial()
        assert caplog.records == []

    def test_intervals_and_the_session_drop_count_accumulate_across_trials(self):
        monitor = self.make()
        monitor.start_trial(1)
        monitor.note_flip(0.0)
        monitor.note_flip(0.010)
        monitor.note_flip(0.040)
        monitor.start_trial(2)
        monitor.note_flip(5.0)
        monitor.note_flip(5.010)
        assert monitor.intervals_s().tolist() == pytest.approx([0.010, 0.030, 0.010])
        assert monitor.n_dropped == 1
        assert monitor.expected_s == pytest.approx(0.010)
        assert monitor.threshold_s == pytest.approx(0.015)

    def test_save_writes_full_log(self, tmp_path):
        monitor = self.make()
        monitor.start_trial(1)
        monitor.note_flip(0.0)
        monitor.note_flip(0.010)
        monitor.note_flip(0.040)
        path = tmp_path / "frames.csv"
        monitor.save(path)
        lines = path.read_text().strip().splitlines()
        assert lines[0] == "trial_index,t,interval_s,dropped"
        assert len(lines) == 3  # header + 2 measured intervals
        assert lines[2].endswith("True")


class TestFrameQAPercentages:
    """The recycle reason and the per-trial line print the dropped fraction
    beside a verdict about the budget. With one fixed decimal, 21 of 209
    frames at the shipped 10% budget read "(10.0%), over the 10% budget";
    whole percents wrote a 7.5% budget as "8%", so 3 of 39 read "(7.7%), over
    the 8% budget". Both contradicted the verdict they came with."""

    @staticmethod
    def monitor(policy="recycle_trial", budget=None, **extra):
        # A budget is only passed under the policy that reads it: under any
        # other the config refuses it, and the default 10% stands.
        thresholds = {} if budget is None else {"max_dropped_fraction": budget}
        cfg = FrameQAConfig(policy=policy, count="late_flips", **thresholds, **extra)
        return FrameMonitor(cfg, refresh_rate_hz=100.0)  # 10 ms period, drop past 15 ms

    @staticmethod
    def trial(monitor, n_frames, n_dropped, index=1):
        """One trial of ``n_frames`` measured intervals, the first
        ``n_dropped`` of them dropped (30 ms against a 10 ms period)."""
        monitor.start_trial(index)
        t = 0.0
        monitor.note_flip(t)
        for frame in range(n_frames):
            t += 0.030 if frame < n_dropped else 0.010
            monitor.note_flip(t)
        return monitor.end_trial()

    @staticmethod
    def warnings(caplog):
        return [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]

    @pytest.mark.parametrize(
        ("n_frames", "n_dropped", "budget", "shown", "shown_budget"),
        [
            # At the shipped budget, one decimal printed 10.05% as "10.0%".
            (209, 21, 0.10, "10.05%", "10%"),
            (119, 6, 0.05, "5.04%", "5%"),
            # Whole percents printed this budget as "8%".
            (39, 3, 0.075, "7.7%", "7.5%"),
        ],
    )
    def test_a_recycled_trial_reads_over_its_budget(
        self, caplog, n_frames, n_dropped, budget, shown, shown_budget
    ):
        monitor = self.monitor(budget=budget)
        with caplog.at_level(logging.WARNING, logger="alhazen.display.frames"):
            summary = self.trial(monitor, n_frames, n_dropped)

        assert summary.recycle
        # The reason is what lands in the trial row (frame_qa_reason).
        assert summary.reason == (
            f"{n_dropped} of {n_frames} frames dropped ({shown}), over the {shown_budget} "
            f"budget (frame_qa.max_dropped_fraction)"
        )
        (line,) = self.warnings(caplog)
        assert f"trial 1: {n_dropped} of {n_frames} frames dropped ({shown})," in line
        assert line.endswith("— trial recycled")

    def test_the_abort_carries_the_same_reason(self):
        monitor = self.monitor(budget=0.075, max_consecutive_recycles=1)
        with pytest.raises(
            FrameQAError, match=r"trial 1: 3 of 39 frames dropped \(7\.7%\), over the 7\.5% budget"
        ):
            self.trial(monitor, 39, 3)

    def test_over_the_budget_reads_over_it_under_every_policy(self, caplog):
        """The runner's failure-streak pause calls a trial over the budget
        under any policy, so its line must not read within it either."""
        monitor = self.monitor(policy="warn")  # the default 10% budget
        with caplog.at_level(logging.WARNING, logger="alhazen.display.frames"):
            summary = self.trial(monitor, 209, 21)

        assert not summary.recycle and summary.reason is None
        (line,) = self.warnings(caplog)
        assert "21 of 209 frames dropped (10.05%)," in line
        assert "recycled" not in line

    def test_exactly_at_the_budget_reads_at_it(self, caplog):
        monitor = self.monitor(budget=0.10)
        with caplog.at_level(logging.WARNING, logger="alhazen.display.frames"):
            summary = self.trial(monitor, 30, 3)

        assert not summary.recycle and summary.reason is None
        (line,) = self.warnings(caplog)
        assert "3 of 30 frames dropped (10.0%)," in line

    @pytest.mark.parametrize("budget", [0.05, 0.075, 0.10])
    def test_next_to_the_budget_the_numbers_never_contradict_the_verdict(self, caplog, budget):
        """Property-style, through the monitor itself: every trial of up to
        120 frames whose drop count sits next to the budget, where rounding
        can carry the fraction onto it."""
        shown_budget = float(threshold_percent(budget).removesuffix("%"))
        for n_frames in range(1, 121):
            edge = budget * n_frames
            near = {math.floor(edge) - 1, math.floor(edge), math.ceil(edge), math.ceil(edge) + 1}
            for n_dropped in sorted(d for d in near if 0 < d <= n_frames):
                over = n_dropped / n_frames > budget
                caplog.clear()
                # A fresh monitor per trial: the consecutive-recycle abort is
                # not what this is about.
                with caplog.at_level(logging.WARNING, logger="alhazen.display.frames"):
                    summary = self.trial(self.monitor(budget=budget), n_frames, n_dropped)

                assert summary.recycle is over
                (line,) = self.warnings(caplog)
                shown = re.search(r"frames dropped \(([\d.]+)%\)", line)
                assert shown is not None, line
                printed = float(shown.group(1))
                assert (printed > shown_budget) if over else (printed <= shown_budget), line
                if over:
                    assert summary.reason is not None
                    stated = re.search(r"\(([\d.]+)%\), over the ([\d.]+)% budget", summary.reason)
                    assert stated is not None, summary.reason
                    assert float(stated.group(2)) == shown_budget, summary.reason
                    assert float(stated.group(1)) == printed > shown_budget, summary.reason


class TestSimulatedDisplay:
    def test_unpaced_reports_nominal_rate(self):
        display = SimulatedDisplay(nominal_refresh_hz=60.0, frame_period_s=0.0)
        display.open()
        assert display.measure_refresh_rate(10) == 60.0
        display.flip()
        assert display.flip_count == 1

    def test_messages_are_recorded(self):
        display = SimulatedDisplay(nominal_refresh_hz=60.0, frame_period_s=0.0)
        display.show_message("hello")
        assert display.messages == ["hello"]

    def test_a_message_is_recorded_as_given_and_logged_as_it_would_be_drawn(self, caplog):
        """The log is where an unattended session's messages are read, so it
        carries the text a real display would draw; the lists keep what the
        caller sent, reflow choice included."""
        display = SimulatedDisplay(nominal_refresh_hz=60.0, frame_period_s=0.0)
        with caplog.at_level(logging.INFO, logger="alhazen.display.simulated"):
            display.show_message("Look at\nthe dot.")
            display.show_message("SPACE  resume\nQ      quit", reflow=False)
        assert display.messages == ["Look at\nthe dot.", "SPACE  resume\nQ      quit"]
        assert display.message_calls == [
            ("Look at\nthe dot.", True),
            ("SPACE  resume\nQ      quit", False),
        ]
        logged = [r.getMessage() for r in caplog.records]
        assert logged == [
            "display message: Look at the dot.",
            "display message: SPACE  resume\nQ      quit",
        ]


class _Host:
    """A clock that moves only when something sleeps on it or polls it.

    A sleep returns at the next scheduler tick at or after the time asked
    for, which is what ``time.sleep`` really does; ``tick_s`` is the tick.
    A poll costs 10 us, so a spin makes progress rather than looping forever.
    """

    def __init__(self, tick_s: float) -> None:
        self.t = 0.0
        self.tick_s = tick_s
        self.slept: list[float] = []

    def now(self) -> float:
        self.t += 1e-5
        return self.t

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.t = math.ceil((self.t + seconds) / self.tick_s) * self.tick_s


class TestSimulatedDisplayPacing:
    """A paced flip lands on its deadline whatever the host's sleep costs.

    Sleeping the whole remainder returned one scheduler tick late on every
    frame, and on Windows that tick is 15.6 ms: a 60 Hz simulation ran at
    31 ms a frame and the frame monitor flagged every flip as dropped. These
    drive the wait with a fake clock, so they pin the fix without timing.
    """

    FRAME = 1.0 / 60.0

    def test_sleeps_all_but_the_margin_then_spins_to_the_deadline(self):
        host = _Host(tick_s=0.001)
        _wait_until(self.FRAME, now=host.now, sleep=host.sleep)
        # One clock poll (10 us) happens before the sleep is sized.
        assert host.slept == [pytest.approx(self.FRAME - _SPIN_MARGIN_S, abs=2e-5)]
        # Returned on the deadline, not on the tick after it.
        assert host.t == pytest.approx(self.FRAME, abs=2e-5)

    def test_a_wait_shorter_than_the_margin_only_spins(self):
        host = _Host(tick_s=0.001)
        _wait_until(0.001, now=host.now, sleep=host.sleep)
        assert host.slept == []
        assert host.t == pytest.approx(0.001, abs=2e-5)

    def test_a_deadline_already_passed_returns_at_once(self):
        host = _Host(tick_s=0.001)
        host.t = 0.5
        _wait_until(0.1, now=host.now, sleep=host.sleep)
        assert host.slept == []
        assert host.t == pytest.approx(0.5, abs=2e-5)

    def test_flips_land_one_period_apart(self):
        host = _Host(tick_s=0.001)
        display = SimulatedDisplay(nominal_refresh_hz=60.0, now=host.now, sleep=host.sleep)
        display.flip()
        first = host.t
        for _ in range(3):
            display.flip()
        assert display.flip_count == 4
        assert host.t - first == pytest.approx(3 * self.FRAME, abs=1e-4)
        assert len(host.slept) == 3

    def test_unpaced_never_sleeps(self):
        host = _Host(tick_s=0.001)
        display = SimulatedDisplay(
            nominal_refresh_hz=60.0, frame_period_s=0.0, now=host.now, sleep=host.sleep
        )
        for _ in range(5):
            display.flip()
        assert host.slept == []

    def test_open_requests_fine_ticks_and_close_releases_them(self, monkeypatch):
        calls: list[str] = []

        def request() -> object:
            calls.append("begin")
            return lambda: calls.append("end")

        monkeypatch.setattr(simulated, "_request_fine_timer", request)
        display = SimulatedDisplay(nominal_refresh_hz=60.0)
        display.open()
        display.open()  # idempotent: one request, one release
        assert calls == ["begin"]
        display.close()
        display.close()
        assert calls == ["begin", "end"]

    def test_unpaced_display_leaves_the_timer_alone(self, monkeypatch):
        monkeypatch.setattr(
            simulated, "_request_fine_timer", lambda: pytest.fail("should not be asked")
        )
        display = SimulatedDisplay(nominal_refresh_hz=60.0, frame_period_s=0.0)
        display.open()
        display.close()

    def test_only_windows_is_asked(self, monkeypatch):
        monkeypatch.setattr(simulated.sys, "platform", "linux")
        release = simulated._request_fine_timer()
        release()  # a no-op, not an error


class TestSimulatedDisplayInSimulatedTime:
    """Handed a clock's ``advance``, a flip moves that clock on by one frame
    and waits for nothing — what lets ``build_session(clock=FakeClock())``
    run a whole session in exact, repeatable time."""

    FRAME = 1.0 / 60.0

    @staticmethod
    def never_sleep(seconds: float) -> None:
        pytest.fail(f"a display in simulated time slept for {seconds} s")

    def test_each_flip_advances_the_clock_one_period(self):
        clock = FakeClock(start=5.0)
        display = SimulatedDisplay(
            nominal_refresh_hz=60.0, advance=clock.advance, sleep=self.never_sleep
        )
        for _ in range(3):
            display.flip()
        assert display.flip_count == 3
        assert clock.now() == pytest.approx(5.0 + 3 * self.FRAME)

    def test_an_unpaced_display_still_advances_by_the_nominal_frame(self):
        # "As fast as the machine allows" has no meaning when no real time
        # passes; a zero-length frame would stop the clock and every timed
        # phase with it.
        clock = FakeClock()
        display = SimulatedDisplay(
            nominal_refresh_hz=60.0, frame_period_s=0.0, advance=clock.advance
        )
        display.flip()
        assert clock.now() == pytest.approx(self.FRAME)

    def test_a_deliberate_period_is_the_one_advanced_and_reported(self):
        clock = FakeClock()
        display = SimulatedDisplay(
            nominal_refresh_hz=60.0, frame_period_s=0.02, advance=clock.advance
        )
        display.flip()
        assert clock.now() == pytest.approx(0.02)
        assert display.measure_refresh_rate(10) == pytest.approx(50.0)

    def test_simulated_time_asks_for_no_fine_timer(self, monkeypatch):
        monkeypatch.setattr(
            simulated, "_request_fine_timer", lambda: pytest.fail("should not be asked")
        )
        display = SimulatedDisplay(nominal_refresh_hz=60.0, advance=FakeClock().advance)
        display.open()
        display.close()


class _FakePygletFont:
    """Stands in for `pyglet.font` on a machine with a given set of faces:
    answers `have_font` from that set and records `add_file`, learning the
    face a registered file carries (or refusing a file that is not a font),
    so a test can play a rig with or without a face installed."""

    def __init__(self, installed=(), *, files_carry=None):
        self.installed = set(installed)
        # Registered path -> the face it provides. A path not listed here is
        # "not a font file" and refused, as pyglet refuses one.
        self.files_carry = dict(files_carry or {})
        self.added: list[str] = []

    def have_font(self, name):
        return name in self.installed

    def add_file(self, path):
        self.added.append(path)
        face = self.files_carry.get(path)
        if face is None:
            raise ValueError(f"not a font file: {path}")
        self.installed.add(face)


def _fake_pyglet(monkeypatch, fonts=None):
    """Put a fake `pyglet.font` in sys.modules — by default one with every
    face the backend asks for, so opening a display registers nothing."""
    from alhazen.display import psychopy_backend

    if fonts is None:
        fonts = _FakePygletFont([psychopy_backend.HEADING_FONT, psychopy_backend.MONO_FONT])
    monkeypatch.setitem(__import__("sys").modules, "pyglet", types.SimpleNamespace(font=fonts))
    monkeypatch.setitem(__import__("sys").modules, "pyglet.font", fonts)
    return fonts


class TestFramebufferMatchesTheRigConfig:
    """Everything downstream is degrees computed from `width_px`, and stimuli
    are drawn in framebuffer pixels. A framebuffer that is not the size the
    config claims makes every stimulus the wrong physical size, silently — a
    Retina Mac halves them. These pin the check that refuses to run.
    """

    def _display(self, monkeypatch, *, buffer, client, fullscreen=True, windowed=False):
        from alhazen.config.models import MonitorConfig
        from alhazen.display import psychopy_backend

        class FakeWindow:
            frameBufferSize = buffer
            clientSize = client
            size = buffer
            closed = False

            def close(self):
                self.closed = True

        class FakeVisual:
            Window = staticmethod(lambda **kwargs: FakeWindow())

        monkeypatch.setattr(psychopy_backend, "resolve_monitor", lambda monitor: None)
        monkeypatch.setitem(
            __import__("sys").modules, "psychopy", types.SimpleNamespace(visual=FakeVisual)
        )
        monkeypatch.setitem(__import__("sys").modules, "psychopy.visual", FakeVisual)
        _fake_pyglet(monkeypatch)
        monitor = MonitorConfig(
            width_px=1920,
            height_px=1080,
            width_cm=52.0,
            distance_cm=57.0,
            refresh_rate_hz=120.0,
            fullscreen=fullscreen,
        )
        return psychopy_backend.PsychoPyDisplay(monitor, windowed=windowed)

    def test_a_matching_framebuffer_opens(self, monkeypatch):
        display = self._display(monkeypatch, buffer=(1920, 1080), client=(1920, 1080))
        display.open()
        assert display.window is not None

    def test_a_refused_framebuffer_closes_the_window_even_before_yielding(self, monkeypatch):
        display = self._display(monkeypatch, buffer=(1280, 720), client=(1280, 720))
        windows = []
        check = display._check_pixels_are_what_the_config_says

        def check_pixels():
            windows.append(display.window)
            check()

        monkeypatch.setattr(display, "_check_pixels_are_what_the_config_says", check_pixels)
        with pytest.raises(DisplayError), opened_display(display):
            pytest.fail("a refused display must not be yielded")
        assert windows[0].closed
        assert display.window is None

    def test_a_failed_cleanup_preserves_the_reason_opening_was_refused(self, monkeypatch, caplog):
        display = self._display(monkeypatch, buffer=(1280, 720), client=(1280, 720))

        def fail_close():
            raise RuntimeError("window close failed")

        monkeypatch.setattr(display, "close", fail_close)
        with pytest.raises(DisplayError, match="1280x720"):
            display.open()
        assert "window close failed" in caplog.text

    def test_a_retina_framebuffer_refuses_and_says_what_to_put_in_the_config(self, monkeypatch):
        """The Mac case: 1920x1080 points, 3840x2160 device pixels. PsychoPy's
        `units="pix"` then means the small pixels, so every size is doubled."""
        display = self._display(monkeypatch, buffer=(3840, 2160), client=(1920, 1080))
        with pytest.raises(DisplayError) as caught:
            display.open()
        message = str(caught.value)
        assert "3840x2160" in message and "1920x1080" in message
        assert "2x" in message  # names the factor everything would be wrong by
        assert "NATIVE pixel count" in message

    def test_a_windowed_run_is_not_refused_only_warned(self, monkeypatch, caplog):
        """A dev window is smaller than the panel by definition. Sizes in
        degrees are still right; only the edges are clipped."""
        display = self._display(monkeypatch, buffer=(1200, 800), client=(1200, 800), windowed=True)
        with caplog.at_level(logging.WARNING):
            display.open()
        assert display.window is not None
        assert "clipped" in caplog.text

    def test_a_backend_that_reports_no_framebuffer_warns_rather_than_crashing(
        self, monkeypatch, caplog
    ):
        display = self._display(monkeypatch, buffer=None, client=(1920, 1080))
        with caplog.at_level(logging.WARNING):
            display.open()
        assert "could not be checked" in caplog.text


class _FakeTextStim:
    """Stands in for `visual.TextStim`: keeps its keyword arguments, counts
    draws, and reports a bounding box the way PsychoPy's does, so a test can
    check what would have been laid out without a renderer."""

    bounding_box: tuple[float, float] | None = (600.0, 200.0)

    def __init__(self, window, **kwargs):
        self.window = window
        self.kwargs = kwargs
        self.text = kwargs["text"]
        self.draws = 0

    @property
    def boundingBox(self):  # noqa: N802 — PsychoPy's spelling
        if self.bounding_box is None:
            raise AttributeError("no layout")
        return self.bounding_box

    def draw(self):
        self.draws += 1
        self.window.drawn.append(self)


class _MeasuringTextStim(_FakeTextStim):
    """A text stand-in that lays itself out, closely enough to test stacking.

    Every character is 0.55 text heights wide, a line wraps at the wrap
    width, and each line is 1.2 text heights tall. Not pyglet's layout, but
    the same shape of answer: longer text, or a narrower measure, is taller.
    """

    @property
    def boundingBox(self):  # noqa: N802 — PsychoPy's spelling
        size = self.kwargs["height"]
        wrap = self.kwargs["wrapWidth"]
        per_line = max(1, int(wrap // (size * 0.55)))
        paragraphs = str(self.text).split("\n")
        lines = sum(max(1, -(-len(part) // per_line)) for part in paragraphs)
        longest = max(len(part) for part in paragraphs)
        return (min(wrap, longest * size * 0.55), lines * size * 1.2)


class _FakeRect:
    def __init__(self, window, **kwargs):
        self.window = window
        self.kwargs = kwargs
        self.draws = 0

    def draw(self):
        self.draws += 1
        self.window.drawn.append(self)


class _FakeWindow:
    """An open PsychoPy window as the backend sees it: something to draw
    into and flip, with a handle that can be raised to the foreground."""

    frameBufferSize = (1920, 1080)  # noqa: N815 — PsychoPy's spelling
    clientSize = (1920, 1080)  # noqa: N815
    size = (1920, 1080)

    def __init__(self):
        self.drawn: list = []
        self.flips = 0
        self.activations = 0
        self.winHandle = types.SimpleNamespace(activate=self._activate)  # noqa: N815

    def _activate(self):
        self.activations += 1

    def flip(self, clearBuffer=True):  # noqa: N803 — PsychoPy's spelling
        self.flips += 1


def _open_psychopy_display(
    monkeypatch, *, fonts=None, width_px=1920, height_px=1080, text_stim=None
):
    """A PsychoPyDisplay opened against fake `psychopy.visual` classes and a
    fake `pyglet.font`, with the presentation sleep removed so the test does
    not wait on it. The window is `fonts`-agnostic: pass a _FakePygletFont to
    play a rig that lacks a face."""
    from alhazen.config.models import MonitorConfig
    from alhazen.display import psychopy_backend

    fake_visual = types.SimpleNamespace(
        Window=lambda **kwargs: _FakeWindow(),
        # A measuring stand-in when a test needs text heights that depend on
        # the text; the fixed-size one otherwise.
        TextStim=text_stim or _FakeTextStim,
        Rect=_FakeRect,
    )
    monkeypatch.setattr(psychopy_backend, "resolve_monitor", lambda monitor: None)
    monkeypatch.setitem(
        __import__("sys").modules, "psychopy", types.SimpleNamespace(visual=fake_visual)
    )
    monkeypatch.setitem(__import__("sys").modules, "psychopy.visual", fake_visual)
    _fake_pyglet(monkeypatch, fonts)
    monkeypatch.setattr(psychopy_backend.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(_FakeWindow, "frameBufferSize", (width_px, height_px))
    monkeypatch.setattr(_FakeWindow, "clientSize", (width_px, height_px))
    monkeypatch.setattr(_FakeWindow, "size", (width_px, height_px))
    monitor = MonitorConfig(
        width_px=width_px,
        height_px=height_px,
        width_cm=52.0,
        distance_cm=57.0,
        refresh_rate_hz=120.0,
    )
    display = psychopy_backend.PsychoPyDisplay(monitor)
    display.open()
    return display


class TestMessageBox:
    """A message is the session talking: it is drawn as a terminal — mono
    text on a dark panel outlined in green, sized to what it says — so it
    reads as a panel over the session, and as a different panel from the
    orange pause menu and the red fault."""

    def test_the_text_sits_in_a_box_sized_to_it(self, monkeypatch):
        from alhazen.display import psychopy_backend as pb

        display = _open_psychopy_display(monkeypatch)
        display.show_message("Look at the dot.\nPress SPACE when ready.")

        drawn = display.window.drawn
        rects = [d for d in drawn if isinstance(d, _FakeRect)]
        texts = [d for d in drawn if isinstance(d, _FakeTextStim)]
        assert rects and texts
        # The panel is drawn under the text, every time the text is drawn.
        assert isinstance(drawn[0], _FakeRect)
        assert len(rects) == len(texts) == 2

        text_height = max(18.0, 1080 * 0.022)
        box = rects[0].kwargs
        assert box["lineColor"] == pb.MESSAGE_OUTLINE == pb.TERMINAL_GREEN
        assert box["fillColor"] == pb.MESSAGE_PANEL_FILL
        # Hugging the laid-out text: its bounding box plus the padding.
        assert box["width"] == pytest.approx(600.0 + 2 * pb.MESSAGE_PADDING[0] * text_height)
        assert box["height"] == pytest.approx(200.0 + 2 * pb.MESSAGE_PADDING[1] * text_height)

        text = texts[0].kwargs
        assert text["font"] == pb.MESSAGE_FONT == pb.MONO_FONT
        assert text["color"] == pb.MESSAGE_COLOR == pb.TERMINAL_TEXT
        assert text["alignText"] == "left" and text["anchorHoriz"] == "left"
        assert text["height"] == pytest.approx(text_height)

    def test_the_text_and_its_box_share_a_centre(self, monkeypatch):
        """pyglet centres a wrapped text's WRAP width, not the text, so a
        centre-anchored short message starts half a wrap width left of the
        middle — hundreds of pixels outside a box that hugs it. The text is
        anchored at its left edge instead and moved left by half its own
        measured width, which puts its centre on the box's."""
        from alhazen.display import psychopy_backend as pb

        monkeypatch.setattr(_FakeTextStim, "bounding_box", (140.0, 30.0))
        display = _open_psychopy_display(monkeypatch)
        display.show_message("stage: 2")
        text = next(d for d in display.window.drawn if isinstance(d, _FakeTextStim))
        rect = next(d for d in display.window.drawn if isinstance(d, _FakeRect))
        # The box is centred on the screen (a Rect's pos defaults to 0,0) and
        # the text's left edge sits half its width to the left of that.
        assert "pos" not in rect.kwargs
        assert text.pos == (-70.0, 0.0)
        # So the text lies inside the box, with the padding on each side.
        text_height = max(18.0, 1080 * 0.022)
        half_box = rect.kwargs["width"] / 2
        assert -half_box < text.pos[0] < 0
        right_margin = half_box - (text.pos[0] + 140.0)
        assert right_margin == pytest.approx(pb.MESSAGE_PADDING[0] * text_height)

    def test_the_message_is_presented_twice_from_the_foreground(self, monkeypatch):
        """The instructions are the first frame after the build, when the
        live monitor's browser may have just taken the foreground. Claim it,
        and present twice, or Windows keeps the previous frame."""
        display = _open_psychopy_display(monkeypatch)
        display.show_message("hello")
        assert display.window.flips == 2
        assert display.window.activations == 1

    @pytest.mark.parametrize("bounding_box", [None, (0.0, 0.0)], ids=["no layout", "empty"])
    def test_a_text_with_no_layout_still_gets_a_box_and_says_so(
        self, monkeypatch, caplog, bounding_box
    ):
        """A renderer that cannot report the text's extent (no bounding box,
        or an empty one) is not a reason to draw no box: the box is estimated
        from the wrap width and the line count, the text is centred on the
        same estimate, and the estimate is logged as one."""
        from alhazen.display import psychopy_backend as pb

        monkeypatch.setattr(_FakeTextStim, "bounding_box", bounding_box)
        display = _open_psychopy_display(monkeypatch)
        with caplog.at_level(logging.WARNING):
            # Kept as three lines: the estimate counts them.
            display.show_message("one\ntwo\nthree", reflow=False)
        rect = next(d for d in display.window.drawn if isinstance(d, _FakeRect))
        text = next(d for d in display.window.drawn if isinstance(d, _FakeTextStim))
        text_height = max(18.0, 1080 * 0.022)
        wrap_width = min(1920 * 0.8, text_height * 34)
        assert rect.kwargs["width"] == pytest.approx(wrap_width + 4 * text_height)
        # Three lines at 1.2 line heights each, plus the padding above and below.
        assert rect.kwargs["height"] == pytest.approx(
            3 * text_height * 1.2 + 2 * pb.MESSAGE_PADDING[1] * text_height
        )
        assert text.pos == (-wrap_width / 2, 0.0)
        assert "could not measure the message text" in caplog.text
        assert "3 line(s)" in caplog.text

    def test_instructions_too_tall_for_the_screen_shrink_to_fit_and_say_so(
        self, monkeypatch, caplog
    ):
        """A subject's instructions, laid out, were taller than the rig's
        1080-px screen, and the box was drawn centred: the first and last
        sentences went off the top and bottom with nothing logged. The letters
        shrink instead until the box fits, and the shrink is logged so the text
        gets shortened."""
        from alhazen.display import psychopy_backend as pb

        # 21 source lines of 76 characters wrap to 42 laid-out lines at the
        # usual size, which is about what the rig's instructions came to.
        # Not reflowed, so every one of those lines is laid out as written
        # (TestMessageReflow has what reflow does to a page like this one).
        text = "\n".join("x" * 76 for _ in range(21))
        display = _open_psychopy_display(monkeypatch, text_stim=_MeasuringTextStim)
        with caplog.at_level(logging.WARNING):
            display.show_message(text, reflow=False)

        rect = next(d for d in display.window.drawn if isinstance(d, _FakeRect))
        message = next(d for d in display.window.drawn if isinstance(d, _FakeTextStim))
        usual = max(18.0, 1080 * 0.022)
        assert rect.kwargs["height"] <= 1080 * pb.MESSAGE_SCREEN_FRACTION
        assert usual * pb.MESSAGE_MIN_SCALE <= message.kwargs["height"] < usual
        assert "letters were shrunk" in caplog.text
        # It fits, so it stays centred.
        assert message.pos[1] == 0.0
        assert not hasattr(rect, "pos")

    def test_a_message_that_fits_is_left_at_its_usual_size(self, monkeypatch, caplog):
        display = _open_psychopy_display(monkeypatch, text_stim=_MeasuringTextStim)
        with caplog.at_level(logging.WARNING):
            display.show_message("Look at the dot.\nPress SPACE when ready.")

        message = next(d for d in display.window.drawn if isinstance(d, _FakeTextStim))
        assert message.kwargs["height"] == pytest.approx(max(18.0, 1080 * 0.022))
        assert "letters were shrunk" not in caplog.text
        assert "below the bottom of the screen" not in caplog.text

    def test_a_message_that_cannot_fit_even_shrunk_shows_its_start_and_is_an_error(
        self, monkeypatch, caplog
    ):
        """Past the smallest legible size the text is not shrunk further. The
        box's top goes at the screen's top, so the message reads from its
        start, and the overflow is logged as an error: a subject cannot read
        all of it, and the text has to be shortened."""
        from alhazen.display import psychopy_backend as pb

        text = "\n".join("x" * 76 for _ in range(80))
        display = _open_psychopy_display(monkeypatch, text_stim=_MeasuringTextStim)
        with caplog.at_level(logging.WARNING):
            display.show_message(text, reflow=False)

        rect = next(d for d in display.window.drawn if isinstance(d, _FakeRect))
        message = next(d for d in display.window.drawn if isinstance(d, _FakeTextStim))
        usual = max(18.0, 1080 * 0.022)
        assert message.kwargs["height"] == pytest.approx(usual * pb.MESSAGE_MIN_SCALE)
        box = rect.kwargs["height"]
        assert box > 1080
        assert rect.pos[1] + box / 2 == pytest.approx(540.0)
        assert message.pos[1] == pytest.approx(rect.pos[1])
        errors = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
        assert errors and "below the bottom of the screen" in errors[0]

    def test_the_menu_rows_stay_inside_the_panel_on_a_narrow_display(self, monkeypatch):
        """The rows' wrap width is what pyglet centres, so on a 4:3 display
        the 46-text-height measure would start the rows outside the panel."""
        from alhazen.display import psychopy_backend as pb

        display = _open_psychopy_display(monkeypatch, width_px=1024, height_px=768)
        display.show_menu("PAUSED", "SPACE  resume", color=(1.0, 0.16, -0.70))
        panel = next(d for d in display.window.drawn if isinstance(d, _FakeRect))
        _, rows = (d for d in display.window.drawn if isinstance(d, _FakeTextStim))
        assert rows.kwargs["wrapWidth"] < panel.kwargs["width"]
        assert rows.kwargs["wrapWidth"] == pytest.approx(1024 * pb.MENU_PANEL_FRACTION[0] * 0.9)
        # A widescreen display keeps the measure that fits the longest row.
        wide = _open_psychopy_display(monkeypatch)
        wide.show_menu("PAUSED", "SPACE  resume", color=(1.0, 0.16, -0.70))
        _, wide_rows = (d for d in wide.window.drawn if isinstance(d, _FakeTextStim))
        assert wide_rows.kwargs["wrapWidth"] == pytest.approx(max(16.0, 1080 * 0.019) * 46)

    def test_the_menu_keeps_its_own_colour_and_size(self, monkeypatch):
        """The pause menu is the other panel: same backing, its own colour,
        and a fixed fraction of the screen rather than a text-sized box."""
        from alhazen.display import psychopy_backend as pb

        display = _open_psychopy_display(monkeypatch)
        display.show_menu("PAUSED", "SPACE  resume", color=(1.0, 0.16, -0.70))
        drawn = display.window.drawn
        assert isinstance(drawn[0], _FakeRect)
        assert drawn[0].kwargs["lineColor"] == (1.0, 0.16, -0.70)
        assert drawn[0].kwargs["width"] == pytest.approx(1920 * pb.MENU_PANEL_FRACTION[0])
        assert drawn[0].kwargs["height"] == pytest.approx(1080 * pb.MENU_PANEL_FRACTION[1])
        heading, rows = (d for d in drawn if isinstance(d, _FakeTextStim))
        assert heading.kwargs["font"] == pb.HEADING_FONT
        assert rows.kwargs["font"] == pb.MENU_FONT == pb.MONO_FONT
        assert display.window.flips == 1


# A page of instructions hard-wrapped at 74 columns, as an instructions.md is:
# longer than the message's measure (34 text heights, 61 characters in
# _MeasuringTextStim), so each source line left as a line wraps into a full
# line and a stub.
_HARD_WRAPPED_PAGE = "\n".join(("abcd " * 15).strip() for _ in range(21))


class TestMessageReflow:
    """show_message treats its text as prose unless told not to: hard-wrapped
    lines are joined before layout, so the display's wrapping is the only
    wrapping. The rule itself is pinned in test_display_text.py."""

    def test_the_text_drawn_is_reflowed_by_default(self, monkeypatch):
        from alhazen.display import reflow

        text = "Look at the dot and\nkeep looking.\n\nPress SPACE\nwhen ready."
        display = _open_psychopy_display(monkeypatch)
        display.show_message(text)
        drawn = next(d for d in display.window.drawn if isinstance(d, _FakeTextStim))
        assert drawn.text == reflow(text)
        assert drawn.text == "Look at the dot and keep looking.\n\nPress SPACE when ready."

    def test_reflow_false_draws_the_text_exactly_as_given(self, monkeypatch):
        text = "PAUSED\n\nSPACE   resume\nQ       quit\n"
        display = _open_psychopy_display(monkeypatch)
        display.show_message(text, reflow=False)
        drawn = next(d for d in display.window.drawn if isinstance(d, _FakeTextStim))
        assert drawn.text == text

    def test_a_hard_wrapped_page_keeps_its_letter_size_once_reflowed(self, monkeypatch, caplog):
        """The case the issue was about: the same page, wrapped twice, came
        out 42 lines tall and shrank its letters to fit; reflowed, it is 26
        lines and fits at the usual size."""
        usual = max(18.0, 1080 * 0.022)
        heights = {}
        for reflow in (True, False):
            display = _open_psychopy_display(monkeypatch, text_stim=_MeasuringTextStim)
            caplog.clear()
            with caplog.at_level(logging.WARNING):
                display.show_message(_HARD_WRAPPED_PAGE, reflow=reflow)
            message = next(d for d in display.window.drawn if isinstance(d, _FakeTextStim))
            box = next(d for d in display.window.drawn if isinstance(d, _FakeRect))
            heights[reflow] = (message.kwargs["height"], box.kwargs["height"])
            shrunk = "letters were shrunk" in caplog.text
            assert shrunk is (not reflow)
        assert heights[True][0] == pytest.approx(usual)
        assert heights[False][0] < usual

    def test_the_box_is_sized_from_the_reflowed_text(self, monkeypatch, caplog):
        """Reflow happens before anything is measured: with no layout to ask,
        the estimate counts the lines that will be drawn, not the source's."""
        monkeypatch.setattr(_FakeTextStim, "bounding_box", None)
        display = _open_psychopy_display(monkeypatch)
        with caplog.at_level(logging.WARNING):
            display.show_message("one\ntwo\nthree")
        assert "1 line(s)" in caplog.text


class TestEveryBackendTakesReflow:
    """A caller that keeps its line breaks passes reflow=False to whatever
    display it was given, so every backend — and every public fake standing
    in for one — must accept it the same way: keyword-only, on by default."""

    @pytest.mark.parametrize(
        "backend",
        ["DisplayBackend", "PsychoPyDisplay", "SimulatedDisplay", "FakeDisplay"],
    )
    def test_the_signature_matches_the_protocol(self, backend):
        import inspect

        import alhazen.display as display_pkg
        import alhazen.testing as testing_pkg

        cls = getattr(display_pkg, backend, None) or getattr(testing_pkg, backend)
        parameter = inspect.signature(cls.show_message).parameters["reflow"]
        assert parameter.kind is inspect.Parameter.KEYWORD_ONLY
        assert parameter.default is True

    def test_the_fake_display_records_what_it_was_given(self):
        from alhazen.testing import FakeClock, FakeDisplay

        display = FakeDisplay(FakeClock())
        display.show_message("hard\nwrapped")
        display.show_message("laid\nout", reflow=False)
        # As given: reflowing is the real display's job, not the fake's.
        assert display.messages == ["hard\nwrapped", "laid\nout"]
        assert display.message_calls == [("hard\nwrapped", True), ("laid\nout", False)]


class TestTheMenuNeverDrawsTextOverText:
    """The failed-trials pause screen was unreadable. The heading and the rows
    sat at fixed distances below the panel's top, which left room for one line
    of heading, and a fault heading is a sentence: at heading size it wrapped
    onto second and third lines that were drawn straight over the rows. The
    parts are now measured and stacked, a heading too long for one line is
    split at its dash into a big headline and a smaller instruction, and the
    panel grows when the content needs it."""

    STREAK = (
        "6 TRIALS FAILED IN A ROW — last NO_SACCADE, and 4 of them dropped over 10% of "
        "their frames; check the display before recalibrating"
    )
    BODY = "\n".join(
        [
            "Paused — browser controls are enabled.",
            "",
            "SPACE   resume",
            "C       calibrate the eye tracker",
            "V       validate the calibration",
            "D       drift correct",
            "R       give a reward",
            "ESC     quit the session",
        ]
    )
    RED = (1.0, -0.4, -0.4)

    @staticmethod
    def _texts(display):
        return [d for d in display.window.drawn if isinstance(d, _FakeTextStim)]

    @staticmethod
    def _span(stim):
        """(top, bottom) of a top-anchored text, in window pixels."""
        return stim.pos[1], stim.pos[1] - stim.boundingBox[1]

    def test_a_fault_heading_too_long_for_one_line_is_split_and_stacked(self, monkeypatch):
        display = _open_psychopy_display(monkeypatch, text_stim=_MeasuringTextStim)
        display.show_menu(self.STREAK, self.BODY, color=self.RED)

        heading, instruction, rows = self._texts(display)
        assert heading.text == "6 TRIALS FAILED IN A ROW"
        assert instruction.text.startswith("last NO_SACCADE, and 4 of them dropped")
        assert instruction.kwargs["height"] < heading.kwargs["height"]

        heading_top, heading_bottom = self._span(heading)
        instruction_top, instruction_bottom = self._span(instruction)
        rows_top, rows_bottom = self._span(rows)
        assert instruction_top <= heading_bottom, "the instruction is drawn over the heading"
        assert rows_top <= instruction_bottom, "the rows are drawn over the instruction"

        panel = display.window.drawn[0]
        half = panel.kwargs["height"] / 2
        assert heading_top <= half and rows_bottom >= -half, "text spills out of the panel"

    def test_a_heading_that_fits_on_one_line_is_drawn_whole(self, monkeypatch):
        """A short heading such as "BLOCK 1 OF 2 COMPLETE — REST" reads best
        whole; its last word is the point of it."""
        display = _open_psychopy_display(monkeypatch, text_stim=_MeasuringTextStim)
        display.show_menu("BLOCK 1 OF 2 COMPLETE — REST", self.BODY, color=self.RED)

        heading, rows = self._texts(display)
        assert heading.text == "BLOCK 1 OF 2 COMPLETE — REST"
        assert self._span(rows)[0] <= self._span(heading)[1]

    def test_a_long_heading_with_nothing_to_split_on_still_pushes_the_rows_down(self, monkeypatch):
        title = (
            "A HEADING WITH NO SEPARATOR THAT IS FAR TOO LONG TO FIT ON ONE LINE AT HEADING SIZE"
        )
        display = _open_psychopy_display(monkeypatch, text_stim=_MeasuringTextStim)
        display.show_menu(title, self.BODY, color=self.RED)

        heading, rows = self._texts(display)
        assert heading.text == title
        assert heading.boundingBox[1] > heading.kwargs["height"] * 1.8, "the title did not wrap"
        assert self._span(rows)[0] <= self._span(heading)[1]

    def test_the_panel_grows_when_the_menu_needs_more_room(self, monkeypatch):
        from alhazen.display import psychopy_backend as pb

        body = "\n".join(f"K{index:<6} a menu row" for index in range(30))
        display = _open_psychopy_display(monkeypatch, text_stim=_MeasuringTextStim)
        display.show_menu(self.STREAK, body, color=self.RED)

        panel = display.window.drawn[0]
        assert panel.kwargs["height"] > 1080 * pb.MENU_PANEL_FRACTION[1]
        _, rows_bottom = self._span(self._texts(display)[-1])
        assert rows_bottom >= -panel.kwargs["height"] / 2

    def test_a_menu_taller_than_the_screen_says_so(self, monkeypatch, caplog):
        import logging

        body = "\n".join(f"K{index:<6} a menu row" for index in range(60))
        display = _open_psychopy_display(monkeypatch, text_stim=_MeasuringTextStim)
        with caplog.at_level(logging.WARNING):
            display.show_menu(self.STREAK, body, color=self.RED)

        assert display.window.drawn[0].kwargs["height"] == 1080
        assert "the pause menu needs" in caplog.text

    def test_the_split_happens_at_the_first_dash_only(self):
        from alhazen.display.psychopy_backend import split_menu_title

        assert split_menu_title("6 TRIALS FAILED IN A ROW — last X; check it") == (
            "6 TRIALS FAILED IN A ROW",
            "last X; check it",
        )
        assert split_menu_title("A — B — C") == ("A", "B — C")
        assert split_menu_title("PAUSED") == ("PAUSED", None)
        assert split_menu_title("TRAILING — ") == ("TRAILING — ", None)


class TestFonts:
    """pyglet draws a face it cannot find in the system default and says
    nothing, so the pause menu's key column would silently stop lining up on
    a rig without DejaVu Sans Mono. Opening the display registers a missing
    face from the copy a PsychoPy install carries, and warns when it cannot."""

    def _bundled(self, monkeypatch, tmp_path, faces):
        """Point the backend's bundled-file lookup at files under tmp_path,
        creating the ones in `faces` (face -> exists)."""
        from alhazen.display import psychopy_backend as pb

        paths = {face: tmp_path / f"{face.replace(' ', '')}.ttf" for face in faces}
        for face, exists in faces.items():
            if exists:
                paths[face].write_bytes(b"\x00\x01\x00\x00 fake ttf")
        monkeypatch.setattr(pb, "_bundled_font_files", lambda: paths)
        return {str(path): face for face, path in paths.items()}

    def test_installed_faces_are_left_alone(self, monkeypatch, caplog):
        fonts = _FakePygletFont(["Noto Sans", "DejaVu Sans Mono"])
        with caplog.at_level(logging.INFO):
            _open_psychopy_display(monkeypatch, fonts=fonts)
        assert fonts.added == []
        assert "face" not in caplog.text

    def test_a_missing_face_is_registered_from_the_bundled_copy(
        self, monkeypatch, tmp_path, caplog
    ):
        from alhazen.display import psychopy_backend as pb

        carry = self._bundled(monkeypatch, tmp_path, {pb.HEADING_FONT: True, pb.MONO_FONT: True})
        fonts = _FakePygletFont([], files_carry=carry)  # a fresh rig: neither face
        with caplog.at_level(logging.INFO):
            _open_psychopy_display(monkeypatch, fonts=fonts)
        assert sorted(fonts.added) == sorted(carry)
        assert fonts.have_font(pb.MONO_FONT) and fonts.have_font(pb.HEADING_FONT)
        assert caplog.text.count("registered it from") == 2
        assert not [r for r in caplog.records if r.levelno >= logging.WARNING]

    def test_only_the_missing_face_is_registered(self, monkeypatch, tmp_path):
        from alhazen.display import psychopy_backend as pb

        carry = self._bundled(monkeypatch, tmp_path, {pb.HEADING_FONT: True, pb.MONO_FONT: True})
        fonts = _FakePygletFont([pb.HEADING_FONT], files_carry=carry)
        _open_psychopy_display(monkeypatch, fonts=fonts)
        assert [carry[p] for p in fonts.added] == [pb.MONO_FONT]

    @pytest.mark.parametrize(
        "bundled",
        [
            pytest.param({}, id="package not importable"),
            pytest.param({"DejaVu Sans Mono": False}, id="file missing"),
            pytest.param({"DejaVu Sans Mono": True}, id="pyglet refuses the file"),
        ],
    )
    def test_a_face_that_cannot_be_had_is_warned_about(
        self, monkeypatch, tmp_path, caplog, bundled
    ):
        """Every way the bundled copy can fail ends in the same warning
        naming the face, and the display still opens: a menu in the wrong
        face is still a menu."""
        from alhazen.display import psychopy_backend as pb

        self._bundled(monkeypatch, tmp_path, bundled)
        # files_carry is empty, so a file that exists is "not a font file".
        fonts = _FakePygletFont([pb.HEADING_FONT])
        with caplog.at_level(logging.WARNING):
            display = _open_psychopy_display(monkeypatch, fonts=fonts)
        assert display.window is not None
        warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
        assert len(warnings) == 1
        assert "'DejaVu Sans Mono' face is not installed" in warnings[0]
        assert "system default face" in warnings[0]

    def test_the_bundled_files_come_from_the_packages_a_psychopy_install_carries(
        self, monkeypatch, tmp_path
    ):
        """PsychoPy's own assets for the sans, matplotlib's data directory
        (PsychoPy depends on it) for the mono; a package that is not
        importable leaves its face out rather than failing the lookup."""
        from alhazen.display import psychopy_backend as pb

        sys_modules = __import__("sys").modules
        fake_psychopy = types.SimpleNamespace(__file__=str(tmp_path / "psychopy" / "__init__.py"))
        fake_matplotlib = types.SimpleNamespace(get_data_path=lambda: str(tmp_path / "mpl-data"))
        monkeypatch.setitem(sys_modules, "psychopy", fake_psychopy)
        monkeypatch.setitem(sys_modules, "matplotlib", fake_matplotlib)
        files = pb._bundled_font_files()
        assert files == {
            pb.HEADING_FONT: tmp_path / "psychopy" / "assets" / "fonts" / "NotoSans-Regular.ttf",
            pb.MONO_FONT: tmp_path / "mpl-data" / "fonts" / "ttf" / "DejaVuSansMono.ttf",
        }
        # None in sys.modules is how Python says "this import fails".
        monkeypatch.setitem(sys_modules, "matplotlib", None)
        assert list(pb._bundled_font_files()) == [pb.HEADING_FONT]


class TestAMissingPsychoPyIsNamedWithItsInterpreter:
    """The owner's first demo from the dashboard died on a raw
    ModuleNotFoundError: the project's environment had alhazen but no
    PsychoPy. Every way in to PsychoPy now ends in one DisplayError that says
    WHICH interpreter lacks it and what to install into it."""

    def _missing(self, monkeypatch):
        # None in sys.modules is how Python says "this import fails": it
        # raises ModuleNotFoundError naming psychopy, exactly as an
        # environment without it does, whether or not this one has it.
        monkeypatch.setitem(__import__("sys").modules, "psychopy", None)
        # On a Python PsychoPy installs on, whichever runs the suite (CI's
        # 3.13 job is outside them; that message has its own test).
        from alhazen.display import psychopy_backend as pb

        monkeypatch.setattr(pb, "psychopy_supports_this_python", lambda: True)

    def test_opening_a_window_without_psychopy_names_the_interpreter_and_the_install(
        self, monkeypatch
    ):
        from alhazen.config.models import MonitorConfig
        from alhazen.display import psychopy_backend as pb

        self._missing(monkeypatch)
        # The DPI declaration is Windows-only and tested on its own below.
        monkeypatch.setattr(pb, "declare_dpi_awareness", lambda: "stub")
        monitor = MonitorConfig(
            width_px=800, height_px=600, width_cm=40.0, distance_cm=57.0, refresh_rate_hz=60.0
        )
        with pytest.raises(DisplayError) as caught:
            pb.PsychoPyDisplay(monitor).open()
        message = str(caught.value)
        executable = __import__("sys").executable
        assert message.startswith(
            f"PsychoPy is not installed in the Python environment this runs in ({executable})"
        )
        assert "opening a window needs it" in message
        # PsychoPy comes with alhazen-vision from 3.8.15: the fix is updating
        # alhazen through that same interpreter, under the distribution's real
        # name (a bare `alhazen` is someone else's), never an extra.
        assert "comes with alhazen-vision from 3.8.15" in message
        assert f'"{executable}" -m pip install --upgrade "alhazen-vision"' in message
        assert "[psychopy]" not in message
        # And the way for a uv-made environment, which has no pip and whose
        # next `uv sync` would undo a pip install: sync to a lock that has it.
        assert "uv sync --locked" in message
        assert "Project settings" in message
        # The ImportError stays attached for whoever wants the traceback.
        assert isinstance(caught.value.__cause__, ModuleNotFoundError)

    def test_a_psychopy_that_is_there_but_broken_is_told_apart(self, monkeypatch):
        """A dependency of PsychoPy missing is not PsychoPy missing: the fix is
        to repair that install, and the import's own error says what broke."""
        from alhazen.display import psychopy_backend as pb
        from alhazen.display.psychopy_backend import psychopy_missing

        monkeypatch.setattr(pb, "psychopy_supports_this_python", lambda: True)

        broken = ModuleNotFoundError("No module named 'pyglet'", name="pyglet")
        message = str(psychopy_missing(broken, "registering a monitor"))
        assert "is installed in the Python environment this runs in" in message
        assert "could not be imported (ModuleNotFoundError: No module named 'pyglet')" in message
        assert "registering a monitor needs it" in message
        assert "Repair that installation" in message
        assert "uv sync --locked" in message
        other = str(psychopy_missing(ImportError("DLL load failed")))
        assert "could not be imported (ImportError: DLL load failed)" in other

    def test_the_monitor_registry_says_the_same_thing(self, monkeypatch):
        from alhazen.display import monitors

        self._missing(monkeypatch)
        with pytest.raises(DisplayError) as caught:
            monitors.registered_names()
        message = str(caught.value)
        assert __import__("sys").executable in message
        assert "reading or writing PsychoPy's monitor records needs it" in message
        assert 'pip install --upgrade "alhazen-vision"' in message

    def test_a_python_psychopy_does_not_install_on_says_so(self, monkeypatch):
        """Outside PsychoPy's Pythons (3.13, or 3.12 on Windows) alhazen
        installs without it and no install command can help: the message
        names the Python and sends the person to another interpreter."""
        import sys

        from alhazen.display import psychopy_backend as pb

        monkeypatch.setattr(pb, "psychopy_supports_this_python", lambda: False)
        missing = ModuleNotFoundError("No module named 'psychopy'", name="psychopy")
        message = str(pb.psychopy_missing(missing))
        version = f"{sys.version_info[0]}.{sys.version_info[1]}"
        assert f"That is Python {version}" in message
        assert "PsychoPy installs on Python 3.10 to" in message
        assert "Project settings" in message
        assert "pip install" not in message

    def test_which_pythons_psychopy_installs_on(self, monkeypatch):
        """The same limits as pyproject.toml's marker."""
        import sys

        from alhazen.display import psychopy_backend as pb

        cases = [
            ("linux", (3, 10, 0), True),
            ("linux", (3, 12, 4), True),
            ("linux", (3, 13, 0), False),
            ("darwin", (3, 12, 1), True),
            ("win32", (3, 11, 9), True),
            ("win32", (3, 12, 0), False),
            ("linux", (3, 9, 18), False),
        ]
        for platform, info, expected in cases:
            monkeypatch.setattr(sys, "platform", platform)
            monkeypatch.setattr(sys, "version_info", info)
            assert pb.psychopy_supports_this_python() is expected, (platform, info)

    def test_the_page_offers_the_same_install_command(self):
        """workspace_shell.js warns before a launch with the same command the error
        prints after one; the two must not drift apart."""
        from pathlib import Path

        import alhazen.cli
        from alhazen.display.psychopy_backend import PSYCHOPY_INSTALL

        script = (Path(alhazen.cli.__file__).parent / "assets" / "workspace_shell.js").read_text(
            encoding="utf-8"
        )
        from alhazen.display.psychopy_backend import PSYCHOPY_INSTALL_UV

        assert PSYCHOPY_INSTALL == 'pip install --upgrade "alhazen-vision"'
        assert f"const PSYCHOPY_INSTALL = '{PSYCHOPY_INSTALL}';" in script
        assert f"const PSYCHOPY_INSTALL_UV = '{PSYCHOPY_INSTALL_UV}';" in script


class _FakeFunction:
    """A ctypes entry point: records its calls, then returns or raises."""

    def __init__(self, outcome):
        self.outcome = outcome
        self.calls = []

    def __call__(self, *args):
        self.calls.append(args)
        if isinstance(self.outcome, BaseException):
            raise self.outcome
        return self.outcome


def _windll(shcore=0, user32=1):
    """A stand-in for ctypes.windll. `shcore`/`user32` are what the two
    calls return (an HRESULT, a BOOL) or raise; None leaves the DLL without
    the entry point, as Windows before 8.1 has no SetProcessDpiAwareness."""

    def dll(name, outcome):
        return types.SimpleNamespace(**({} if outcome is None else {name: _FakeFunction(outcome)}))

    return types.SimpleNamespace(
        shcore=dll("SetProcessDpiAwareness", shcore),
        user32=dll("SetProcessDPIAware", user32),
    )


# HRESULTs as ctypes hands them back: signed ints.
E_ACCESSDENIED = 0x80070005 - 2**32
E_INVALIDARG = 0x80070057 - 2**32


class TestDpiAwareness:
    """At 150 % Windows scaling a process that has not declared itself
    DPI-aware is handed a 1707x960 "fullscreen" on a 2560x1440 panel (this
    PC's laptop rig, seen in its console). The backend declares awareness
    before any window opens."""

    def test_per_monitor_awareness_is_asked_for_first(self, caplog):
        from alhazen.display import psychopy_backend as pb

        windll = _windll(shcore=0)
        with caplog.at_level(logging.INFO):
            assert pb.declare_dpi_awareness(windll, "win32") == "per-monitor DPI aware"
        assert windll.shcore.SetProcessDpiAwareness.calls == [(2,)]
        # Declared once: the fallback is not also called.
        assert windll.user32.SetProcessDPIAware.calls == []
        assert "per-monitor DPI awareness" in caplog.text

    def test_a_mode_already_fixed_is_left_alone_and_said(self, caplog):
        from alhazen.display import psychopy_backend as pb

        windll = _windll(shcore=E_ACCESSDENIED)
        with caplog.at_level(logging.INFO):
            assert pb.declare_dpi_awareness(windll, "win32") == "DPI awareness already set"
        assert windll.user32.SetProcessDPIAware.calls == []
        assert "already set" in caplog.text

    @pytest.mark.parametrize("shcore", [None, OSError("shcore.dll not found"), E_INVALIDARG])
    def test_without_per_monitor_awareness_it_falls_back_to_system_awareness(self, shcore, caplog):
        """No shcore entry point (before Windows 8.1), no shcore at all, or
        an error it answers with: the older call still gets device pixels on
        a single-monitor rig."""
        from alhazen.display import psychopy_backend as pb

        windll = _windll(shcore=shcore, user32=1)
        with caplog.at_level(logging.INFO):
            assert pb.declare_dpi_awareness(windll, "win32") == "system DPI aware"
        assert windll.user32.SetProcessDPIAware.calls == [()]
        assert "per-monitor awareness was refused" in caplog.text

    @pytest.mark.parametrize("user32", [0, OSError("user32 refused")])
    def test_when_neither_call_works_it_warns_with_the_consequence(self, user32, caplog):
        """Not an error: at 100 % scaling an unaware process gets the right
        pixels. At any other the framebuffer check refuses with numbers, and
        this warning, earlier in the console, says why."""
        from alhazen.display import psychopy_backend as pb

        windll = _windll(shcore=E_INVALIDARG, user32=user32)
        with caplog.at_level(logging.WARNING):
            assert pb.declare_dpi_awareness(windll, "win32") == "not DPI aware"
        warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
        assert len(warnings) == 1
        assert "could not declare this process DPI-aware" in warnings[0]
        assert "0x80070057" in warnings[0]
        assert "framebuffer check will refuse" in warnings[0]

    @pytest.mark.parametrize("platform", ["darwin", "linux"])
    def test_elsewhere_nothing_is_called(self, platform):
        from alhazen.display import psychopy_backend as pb

        windll = _windll()
        assert pb.declare_dpi_awareness(windll, platform) == "not Windows: nothing to declare"
        assert windll.shcore.SetProcessDpiAwareness.calls == []
        assert windll.user32.SetProcessDPIAware.calls == []

    def test_it_is_declared_before_the_window_is_made(self, monkeypatch):
        """Windows fixes a process's DPI mode the first time it matters; a
        declaration after the window exists would be too late."""
        from alhazen.config.models import MonitorConfig
        from alhazen.display import psychopy_backend as pb

        order = []

        class FakeWindow:
            frameBufferSize = (800, 600)
            clientSize = (800, 600)
            size = (800, 600)

        def window(**kwargs):
            order.append("window")
            return FakeWindow()

        fake_visual = types.SimpleNamespace(Window=window)
        monkeypatch.setattr(pb, "declare_dpi_awareness", lambda: order.append("dpi"))
        monkeypatch.setattr(pb, "resolve_monitor", lambda monitor: None)
        monkeypatch.setitem(
            __import__("sys").modules, "psychopy", types.SimpleNamespace(visual=fake_visual)
        )
        monkeypatch.setitem(__import__("sys").modules, "psychopy.visual", fake_visual)
        _fake_pyglet(monkeypatch)
        monitor = MonitorConfig(
            width_px=800, height_px=600, width_cm=40.0, distance_cm=57.0, refresh_rate_hz=60.0
        )
        pb.PsychoPyDisplay(monitor).open()
        assert order == ["dpi", "window"]


class TestPygletWindowsTextRepair:
    """pyglet 1.4.11 (PsychoPy's pin on Windows) declares GdipCreateBitmapFromScan0's
    pixel buffer as unsigned bytes in its image codec and fills it with signed
    ones in its font renderer, so ctypes refused the first TextStim: the demo
    died drawing its key table on this PC's laptop rig."""

    @staticmethod
    def _codec(argtypes):
        """A stand-in for sys.modules holding pyglet's GDI+ codec, whose one
        function carries `argtypes` as ctypes would read them."""
        function = types.SimpleNamespace(argtypes=argtypes)
        codec = types.SimpleNamespace(
            gdiplus=types.SimpleNamespace(GdipCreateBitmapFromScan0=function)
        )
        return {"pyglet.image.codecs.gdiplus": codec}, function

    def test_the_broken_declaration_is_made_to_accept_the_renderers_buffer(self):
        import ctypes

        from alhazen.display import psychopy_backend as pb

        c_long, c_void_p = ctypes.c_long, ctypes.c_void_p
        broken = [c_long, c_long, c_long, c_long, ctypes.POINTER(ctypes.c_ubyte), c_void_p]
        modules, function = self._codec(broken)
        # The failure, as ctypes reports it, before the repair.
        with pytest.raises(TypeError, match="expected LP_c_ubyte instance"):
            function.argtypes[4].from_param((ctypes.c_byte * 16)())
        assert pb.repair_pyglet_windows_text(modules) is True
        assert function.argtypes[4] is c_void_p
        # The renderer's signed buffer now passes, and the rest is untouched.
        c_void_p.from_param((ctypes.c_byte * 16)())
        assert function.argtypes[:4] == broken[:4] and function.argtypes[5] is c_void_p
        # Once repaired there is nothing left to repair.
        assert pb.repair_pyglet_windows_text(modules) is False

    @pytest.mark.parametrize("which", ["fixed", "other", "short"])
    def test_a_declaration_that_is_not_the_broken_one_is_left_alone(self, which):
        import ctypes

        from alhazen.display import psychopy_backend as pb

        c_long, c_void_p = ctypes.c_long, ctypes.c_void_p
        declared = {
            # A pyglet that declares the buffer as the renderer fills it.
            "fixed": [c_long] * 4 + [ctypes.POINTER(ctypes.c_byte), c_void_p],
            "other": [c_long] * 4 + [c_void_p, c_void_p],
            "short": [c_long, c_void_p],
        }[which]
        modules, function = self._codec(list(declared))
        assert pb.repair_pyglet_windows_text(modules) is False
        assert function.argtypes == declared

    def test_without_the_codec_nothing_happens(self):
        from alhazen.display import psychopy_backend as pb

        assert pb.repair_pyglet_windows_text({}) is False
