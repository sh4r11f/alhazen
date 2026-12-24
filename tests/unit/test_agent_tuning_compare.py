"""``alhazen.agent.tuning.compare``: measured rows from two hand-written records.

Every record here is written by ``experiment`` below, a description of one small
two-choice experiment: a fixation picture, a stimulus that stays until a key is pressed, a
feedback picture, then the interval between trials. Its arguments are the places two
implementations can differ; ``names`` changes every name an experiment chooses and
nothing else.
"""

from __future__ import annotations

from typing import Any

from alhazen.agent.tuning import Evidence, compare
from alhazen.agent.tuning.compare import differences, pair_trials, segments

FRAME = 1 / 60
PLAIN = {
    "column": "tilt", "left": "left tilt", "right": "right tilt", "cue": "CUE",
    "good": "CORRECT", "bad": "WRONG", "extra": "rt_ms",
}  # fmt: skip
RENAMED = {
    "column": "orientation", "left": "ccw", "right": "cw", "cue": "GO",
    "good": "HIT", "bad": "MISS", "extra": "latency",
}  # fmt: skip


def experiment(
    names: dict[str, str] = PLAIN,
    *,
    counts: tuple[int, int] = (4, 4),
    fixation_frames: int = 30,
    keys: tuple[str, str] = ("f", "j"),
    correct: tuple[bool, bool] = (True, True),
    interval_after_bookkeeping: bool = False,
    sessions: int = 1,
) -> Evidence:
    return Evidence(
        seeds=[1],
        sessions=[
            {
                "task": f"{names['column']}-task",
                "parameters": None,
                "seed": 1,
                "frame_s": FRAME,
                "runs": {
                    "still": _run(names, counts, fixation_frames, keys, correct, 0.0, 0.0),
                    "moving": _run(
                        names, counts, fixation_frames, keys, correct,
                        0.3 if interval_after_bookkeeping else 0.0, 0.2,
                    ),
                },
                "rendered": {
                    "outcome": "rendered",
                    "trials": [
                        _rendered(names, n, side, fixation_frames, keys)
                        for n, side in enumerate(("left", "right"), start=1)
                    ],
                },
            }
            for _ in range(sessions)
        ],
    )  # fmt: skip


def _run(names, counts, fixation_frames, keys, correct, written_late_s, built_late_s):
    """One session: ``written_late_s`` is what the interval grows by when it is timed
    after the bookkeeping, ``built_late_s`` the time building the next trial takes."""
    trials, events, presses = [], [], []
    order = [
        side for side, count in zip(("left", "right"), counts, strict=True) for _ in range(count)
    ]
    t = 0.0
    for n, side in enumerate(order, start=1):
        which = 0 if side == "left" else 1
        start = t + (built_late_s if n > 1 else 0.0)
        cue = start + fixation_frames * FRAME
        press = cue + 0.4
        end = press + 0.5
        events += [
            {"n": n, "name": "TRIAL_START", "t": start, "payload": {}},
            {"n": n, "name": names["cue"], "t": cue, "payload": {}},
            {"n": n, "name": "TRIAL_END", "t": end, "payload": {}},
        ]
        presses.append({"n": n, "key": keys[which], "t": press - FRAME})
        events.append({"n": n, "name": "RESPONSE", "t": press, "payload": {}})
        trials.append(
            {
                "n": n,
                "recorded": True,
                "t_written": end,
                "condition": {names["column"]: names[side]},
                "alhazen": {
                    "outcome": names["good" if correct[which] else "bad"],
                    "completed": True,
                    "success": correct[which],
                },
                "experiment": {names["extra"]: 400},
            }
        )
        t = end + 0.5 + written_late_s
    events.sort(key=lambda e: e["t"])
    return {"outcome": "finished", "trials": trials, "events": events, "keys": presses}


def _rendered(names, n, side, fixation_frames, keys) -> dict[str, Any]:
    key_frame = fixation_frames + 23
    return {
        "n": n,
        "condition": {names["column"]: names[side]},
        "frames": fixation_frames + 54,
        "pictures": [
            {"first_frame": 0, "frames": fixation_frames, "ms": fixation_frames * 1000 * FRAME,
             "events": [], "keys": []},
            {"first_frame": fixation_frames, "frames": 24, "ms": 400.0,
             "events": [{"name": names["cue"], "frame": fixation_frames}],
             "keys": [{"key": keys[0 if side == "left" else 1], "frame": key_frame}]},
            {"first_frame": fixation_frames + 24, "frames": 30, "ms": 1000.0, "events": [],
             "keys": []},
        ],
    }  # fmt: skip


def differing(candidate: Evidence) -> list[str]:
    return [row.measure for row in differences(compare(experiment(), candidate))]


def test_an_experiment_does_not_differ_from_itself():
    rows = compare(experiment(), experiment())
    assert rows
    assert differences(rows) == []
    assert all(row.reference_at and row.candidate_at for row in rows)


def test_changing_every_name_changes_no_row():
    assert differing(experiment(RENAMED)) == []


def test_a_phase_one_frame_too_long_is_one_frame_in_its_picture():
    rows = differences(compare(experiment(), experiment(fixation_frames=31)))
    # The frame is in the picture, and in the one interval that spans the phase.
    cycle = "session 1: key press to the key press of the next trial, ms"
    assert {row.measure for row in rows} == {
        "session 1: rendered trial, picture durations in frames",
        "session 1: rendered trial, picture durations in ms",
        f"{cycle} (still clock)",
        f"{cycle} (moving clock)",
    }
    assert {row.difference["median"] for row in rows if row.measure.startswith(cycle)} == {16.667}
    frames = [row for row in rows if row.measure.endswith("frames")]
    assert len(frames) == 2
    for row in frames:
        assert row.reference == [30, {"key": 24}, 30]
        assert row.candidate == [31, {"key": 24}, 30]
        # The picture a key press ended is marked, and its duration is not compared.
        assert row.difference == [1, "key", 0]
        assert row.reference_at.startswith("sessions/0/rendered/trials/")
    assert {tuple(row.difference) for row in rows if row.measure.endswith("ms")} == {
        (16.667, "key", 0.0)
    }


def test_a_different_proportion_of_conditions_is_in_the_design_rows():
    rows = {r.measure: r for r in differences(compare(experiment(), experiment(counts=(6, 2))))}
    counts = rows["session 1: design: completed trials per condition"]
    assert (counts.reference, counts.candidate, counts.difference) == ([4, 4], [6, 2], [2, -2])
    shares = rows["session 1: design: share of trials per condition"]
    assert (shares.reference, shares.candidate) == ([0.5, 0.5], [0.75, 0.25])
    assert "session 1: design: different conditions" not in rows


def test_swapped_keys_differ_in_what_each_key_produced():
    rows = differences(compare(experiment(), experiment(correct=(False, False))))
    assert {row.measure for row in rows} == {
        "session 1: key 'f': trials ended as",
        "session 1: key 'j': trials ended as",
    }
    assert rows[0].reference == {"completed, success": 4}
    assert rows[0].candidate == {"completed, no success": 4}
    # And pressing the other key for each condition moves the presses between the keys.
    moved = differing(experiment(counts=(6, 2)))
    assert "session 1: key 'f': presses" in moved and "session 1: key 'j': presses" in moved


def test_an_interval_that_grows_only_under_the_moving_clock_is_only_in_its_rows():
    rows = differences(compare(experiment(), experiment(interval_after_bookkeeping=True)))
    assert rows
    assert all("(moving clock)" in row.measure for row in rows)
    gap = next(r for r in rows if "trial end to the next trial start" in r.measure)
    assert gap.reference == {"n": 7, "min": 700.0, "median": 700.0, "max": 700.0}
    assert gap.candidate == {"n": 7, "min": 1000.0, "median": 1000.0, "max": 1000.0}
    assert gap.difference == {"n": 0, "min": 300.0, "median": 300.0, "max": 300.0}
    assert gap.reference_at == "sessions/0/runs/moving/events"
    press = next(r for r in rows if "key press to the next trial start" in r.measure)
    assert press.difference["median"] == 300.0


def test_what_has_no_partner_is_listed_as_not_aligned():
    rows = compare(experiment(), experiment(sessions=2))
    lone = [row for row in rows if not row.aligned]
    assert [(r.measure, r.reference, r.candidate, r.candidate_at) for r in lone] == [
        ("session 2", None, "present", "sessions/1")
    ]
    assert lone[0].differs

    candidate = experiment()
    extra = candidate.sessions[0]["rendered"]["trials"]
    extra.append({**extra[0], "pictures": extra[0]["pictures"][:1]})
    lone = [row for row in compare(experiment(), candidate) if not row.aligned]
    assert [(r.reference, r.candidate, r.candidate_at) for r in lone] == [
        (None, [30], "sessions/0/rendered/trials/2/pictures")
    ]


def test_a_session_that_did_not_finish_is_a_row():
    candidate = experiment()
    candidate.sessions[0]["runs"]["still"].update(outcome="crashed", trials=[], events=[], keys=[])
    rows = {r.measure: r for r in differences(compare(experiment(), candidate))}
    outcome = rows["session 1: outcome (still clock)"]
    assert (outcome.reference, outcome.candidate, outcome.difference) == (
        "finished", "crashed", "different",
    )  # fmt: skip
    assert rows["session 1: trials completed (still clock)"].difference == -8


def test_a_moving_stimulus_is_one_stretch_and_trials_pair_by_their_pictures():
    moving = {
        "pictures": [{"first_frame": i, "frames": 1, "ms": 16.667, "keys": []} for i in range(40)]
    }
    moving["pictures"].insert(0, {"first_frame": 0, "frames": 12, "ms": 200.0, "keys": []})
    assert segments(moving) == [
        {"kind": "fixed", "frames": 12, "ms": 200.0},
        {"kind": "moving", "frames": 40, "ms": 666.68},
    ]
    short = [{"kind": "fixed", "frames": 30}, {"kind": "fixed", "frames": 60}]
    long = [{"kind": "fixed", "frames": 30}, {"kind": "fixed", "frames": 90}]
    late = [{"kind": "fixed", "frames": 31}, {"kind": "fixed", "frames": 90}]
    # Equal trials first, then the same kinds of pictures in order of duration.
    assert pair_trials([short, long], [late, short]) == ([(0, 1), (1, 0)], [], [])
    assert pair_trials([short], [[{"kind": "fixed", "frames": 30}]]) == ([], [0], [0])


def test_two_records_with_nothing_in_them_are_not_reported_as_equal():
    empty = {"sessions": [], "not_produced": [{"part": "sessions", "why": "no sandbox"}]}
    rows = differences(compare(empty, empty))
    assert [(r.measure, r.reference, r.candidate, r.aligned) for r in rows] == [
        ("not produced: sessions", ["no sandbox"], ["no sandbox"], False)
    ]
    (row,) = differences(compare(empty, {"sessions": []}))
    assert (row.reference_at, row.candidate, row.candidate_at) == ("not_produced", None, "")


def test_a_rendering_that_stopped_early_is_not_compared_as_a_whole_one():
    # Both stopped after the same two trials of twelve: every duration row is equal.
    reference, candidate = experiment(), experiment()
    for record in (reference, candidate):
        record.sessions[0]["rendered"].update(outcome="partial", asked=12, missing=10)
    rows = compare(reference, candidate)
    lone = [row for row in rows if not row.aligned]
    assert [(r.measure, r.reference, r.candidate, r.reference_at) for r in lone] == [
        ("session 1: trials asked for and not rendered", 10, 10, "sessions/0/rendered")
    ]
    assert lone[0].differs
    # One side whole, the other not.
    whole = experiment()
    whole.sessions[0]["rendered"].update(asked=2, missing=0)
    (lone_row,) = [row for row in compare(whole, candidate) if not row.aligned]
    assert (lone_row.reference, lone_row.candidate) == (0, 10)
