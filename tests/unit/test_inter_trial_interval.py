"""The inter-trial interval: timed from the trial's end, on every row, with
an error timeout the experiment asks for by name (review 1.5: A-21, D-20).

Synthetic sessions on a fake clock; nothing here opens a window.
"""

from __future__ import annotations

import pytest

from alhazen.config.models import Duration, ErrorTimeout
from alhazen.core.trial import Outcome
from alhazen.task.plan import TrialPlan
from support import COMPLETED, FRAME_S, RunForFrames, SessionHarness

WRONG = Outcome("WRONG", completed=True, success=False)
BROKE = Outcome("BROKE_FIXATION", completed=False)
ITI = 0.5


def session(tmp_path, outcomes, *, bookkeeping_s=0.0, **runner_kwargs):
    """A session whose trials end as ``outcomes``, in order, and whose
    between-trials work (the score hook) takes ``bookkeeping_s``."""
    remaining = list(outcomes)
    harness = None

    def score(record):
        harness.clock.advance(bookkeeping_s)
        return record

    harness = SessionHarness(
        tmp_path,
        n_trials=len(remaining),
        # A trial not completed is served again: past the script, it completes.
        build_trial=lambda setup: TrialPlan(
            phases=[RunForFrames(2, remaining.pop(0) if remaining else COMPLETED)]
        ),
        score=score,
        iti_s=ITI,
        runner_kwargs=runner_kwargs,
    )
    harness.runner.run()
    return harness


def test_the_gap_between_trials_is_the_interval_whatever_bookkeeping_took(tmp_path):
    harness = session(tmp_path, [COMPLETED] * 3, bookkeeping_s=0.12)
    rows = harness.recorder.trials
    assert [row["iti_s"] for row in rows] == [ITI] * 3
    assert "iti_before_s" not in rows[0]
    for before, row in zip(rows, rows[1:], strict=False):
        assert row["iti_before_s"] == pytest.approx(ITI)
        assert row["t_trial_start"] - before["t_trial_end"] == pytest.approx(ITI)


def test_the_legacy_timing_waits_the_interval_after_bookkeeping(tmp_path):
    harness = session(
        tmp_path, [COMPLETED] * 2, bookkeeping_s=0.12, iti_timed_from="after_bookkeeping"
    )
    rows = harness.recorder.trials
    assert rows[0]["iti_s"] == ITI
    # The planned interval, and beside it the longer gap there really was.
    assert rows[1]["iti_before_s"] == pytest.approx(ITI + 0.12)


def test_bookkeeping_longer_than_the_interval_is_recorded_and_the_session_goes_on(tmp_path, caplog):
    harness = session(tmp_path, [COMPLETED] * 3, bookkeeping_s=0.8)
    rows = harness.recorder.trials
    assert len(rows) == 3
    assert rows[1]["iti_s"] == ITI
    assert rows[1]["iti_before_s"] == pytest.approx(0.8)
    assert "longer than its 500 ms inter-trial interval" in caplog.text


@pytest.mark.parametrize(
    ("after", "expected"),
    [
        ("incorrect", [0.0, 1.0, 0.0]),
        ("not_completed", [0.0, 0.0, 1.0]),
        ("incorrect_or_not_completed", [0.0, 1.0, 1.0]),
    ],
)
def test_an_error_timeout_follows_the_trials_it_names(tmp_path, after, expected):
    harness = session(
        tmp_path,
        [COMPLETED, WRONG, BROKE],
        iti_error_timeout_s=1.0,
        iti_error_timeout_after=after,
    )
    rows = harness.recorder.trials
    by_outcome = {row["outcome"]: row for row in rows}
    timeouts = [
        by_outcome[name]["iti_error_timeout_s"] for name in ("COMPLETED", "WRONG", BROKE.name)
    ]
    assert timeouts == expected
    for before, row in zip(rows, rows[1:], strict=False):
        assert before["iti_s"] == ITI + before["iti_error_timeout_s"]
        assert row["iti_before_s"] == pytest.approx(before["iti_s"])


def test_no_timeout_unless_asked_for(tmp_path):
    harness = session(tmp_path, [WRONG, COMPLETED])
    assert [row["iti_error_timeout_s"] for row in harness.recorder.trials][:1] == [0.0]


def test_a_trial_the_display_lost_is_not_the_subjects_error(tmp_path):
    from alhazen.config.models import FrameQAConfig

    harness = None

    class Slow(RunForFrames):
        def on_frame(self, ctx):
            if ctx.trial_index == 1:
                harness.display.next_flip_extra = 3 * FRAME_S
            return super().on_frame(ctx)

    harness = SessionHarness(
        tmp_path,
        n_trials=1,
        build_trial=lambda setup: TrialPlan(phases=[Slow(3, COMPLETED)]),
        frame_qa=FrameQAConfig(
            policy="recycle_trial", max_dropped_fraction=0.1, max_consecutive_recycles=5
        ),
        iti_s=ITI,
        runner_kwargs={
            "iti_error_timeout_s": 1.0,
            "iti_error_timeout_after": "incorrect_or_not_completed",
        },
    )
    harness.runner.run()
    recycled = [row for row in harness.recorder.trials if row["outcome"] == "DROPPED_FRAMES"]
    assert recycled
    assert all(row["iti_error_timeout_s"] == 0.0 for row in recycled)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"iti_error_timeout_s": 1.0},
        {"iti_error_timeout_s": 1.0, "iti_error_timeout_after": "errors"},
        {"iti_error_timeout_s": -1.0, "iti_error_timeout_after": "incorrect"},
        {"iti_timed_from": "whenever"},
    ],
)
def test_an_unstated_policy_is_refused_before_the_session(tmp_path, kwargs):
    with pytest.raises(ValueError):
        SessionHarness(tmp_path, runner_kwargs=kwargs)


def test_the_params_model_names_what_an_error_is():
    with pytest.raises(ValueError):
        ErrorTimeout(duration=Duration(ms=500))
    timeout = ErrorTimeout(duration=Duration(ms=500), after="incorrect")
    assert timeout.applies(completed=True, success=False)
    assert not timeout.applies(completed=False, success=None)
    assert not timeout.applies(completed=True, success=True)
