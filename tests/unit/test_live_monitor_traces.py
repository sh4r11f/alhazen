"""The live monitor's eye-trace panel: the trace store and the payload.

The panel draws each recent trial's gaze path. These tests hold the parts a
reader cannot see on the page: the coordinates are the ones the record's
``*_dva`` columns use, a blink breaks a line, the window starts where the
task says, the colours follow the landing plot's rules, and publishing after
trial N reads only trial N's frames.
"""

from __future__ import annotations

import time
from dataclasses import dataclass

import pytest

from alhazen.live_monitor.panels import TRACE_TRIALS, panel_payload
from alhazen.live_monitor.runtime import live_monitor_state
from alhazen.live_monitor.spec import LiveMonitorPanel, LiveMonitorSpec
from alhazen.live_monitor.traces import MAX_TRACE_POINTS, TraceStore

PX_PER_DEG = 40.0


@dataclass(frozen=True)
class Frame:
    trial_index: int
    frame_index: int
    t: float
    gaze_x_centered_px: float | None
    gaze_y_centered_px: float | None


def px2deg(px: float) -> float:
    return px / PX_PER_DEG


def saccade_frames(
    trial, t0, target_deg, *, fix_frames=30, move_frames=6, land_frames=20, dt=1 / 120, gaps=()
):
    """A trial's frames: fixation at the centre, a straight saccade, landing."""
    tx, ty = target_deg
    frames = []
    n = fix_frames + move_frames + land_frames
    for k in range(n):
        if k < fix_frames:
            x, y = 0.0, 0.0
        elif k < fix_frames + move_frames:
            f = (k - fix_frames + 1) / move_frames
            x, y = tx * f, ty * f
        else:
            x, y = tx, ty
        if k in gaps:
            frames.append(Frame(trial, k, t0 + k * dt, None, None))
        else:
            frames.append(Frame(trial, k, t0 + k * dt, x * PX_PER_DEG, y * PX_PER_DEG))
    return frames


def session(n, *, targets=((6.0, 6.0), (-6.0, -6.0)), stim_on_frame=28, levels=None):
    """n completed trials, their rows and their frames."""
    records, rows = [], []
    t = 10.0
    for i in range(1, n + 1):
        target = targets[i % len(targets)]
        frames = saccade_frames(i, t, target)
        records.extend(frames)
        row = {
            "trial_index": i,
            "completed": True,
            "outcome": "CORRECT",
            "target_x_dva": target[0],
            "target_y_dva": target[1],
            "endpoint_x_dva": target[0],
            "endpoint_y_dva": target[1],
            "t_stim_on": frames[stim_on_frame].t,
            "t_go": frames[stim_on_frame].t,
        }
        if levels is not None:
            row["motion"] = levels[i % len(levels)]
        rows.append(row)
        t = frames[-1].t + 1.0
    return records, rows


def store_for(records, **kwargs):
    store = TraceStore(records, px2deg, **kwargs)
    store.update()
    return store


def traces_panel(**kwargs):
    return LiveMonitorPanel(kind="traces", title="Eye traces", **kwargs)


class TestStore:
    def test_coordinates_match_the_records_dva(self):
        records, rows = session(1, targets=((5.0, -2.5),))
        store = store_for(records)
        trace = store.trace(1, None, None)
        end = trace["segments"][-1][-1]
        # Same conversion as endpoint_x_dva: centred, y up, px / px_per_deg.
        assert end == [rows[0]["endpoint_x_dva"], rows[0]["endpoint_y_dva"]]
        assert trace["segments"][0][0] == [0.0, 0.0]

    def test_a_blink_breaks_the_line(self):
        records = saccade_frames(1, 0.0, (6.0, 0.0), gaps=(10, 11, 12))
        trace = store_for(records).trace(1, None, None)
        assert len(trace["segments"]) == 2
        assert trace["samples"] == len(records) - 3

    def test_thinned_with_every_segment_keeping_its_ends(self):
        records = saccade_frames(1, 0.0, (8.0, 0.0), fix_frames=600, land_frames=600)
        trace = store_for(records).trace(1, None, None)
        points = [p for seg in trace["segments"] for p in seg]
        assert len(points) <= MAX_TRACE_POINTS + 1
        assert points[0] == [0.0, 0.0]
        assert points[-1] == [8.0, 0.0]

    def test_window_by_flip_time(self):
        records = saccade_frames(1, 0.0, (6.0, 0.0))
        store = store_for(records)
        start = records[30].t
        trace = store.trace(1, start, start + 0.02)
        assert trace["start"] == pytest.approx(start)
        assert trace["end"] <= start + 0.02 + 1e-9

    def test_publishing_reads_only_new_frames(self):
        records, _ = session(3000)
        store = TraceStore([], px2deg)
        live: list = []
        store._records = live  # the buffer grows in place, as the session's does
        for i in range(0, len(records), 56):
            live.extend(records[i : i + 56])
            store.update()
        assert store.frames_read == len(records)

    def test_keeps_only_the_most_recent_trials(self):
        records, _ = session(20)
        store = store_for(records, keep=5)
        assert store.trace(15, None, None) is None
        assert store.trace(20, None, None) is not None


class TestPayload:
    def test_draws_each_trial_from_the_response_onset(self):
        records, rows = session(10)
        store = store_for(records)
        for row in rows:
            store.note_onset(row["trial_index"], "STIM_ON")
        payload = panel_payload(
            traces_panel(target_x="target_x_dva", target_y="target_y_dva"), rows, [], traces=store
        )
        assert payload["form"] == "traces"
        assert len(payload["traces"]) == 10
        # Starts at the onset flip: the fixation frames before it are gone.
        first = payload["traces"][0]["segments"][0]
        assert first[0] == [0.0, 0.0]
        assert payload["traces"][0]["duration_ms"] < 56 * 1000 / 120
        assert payload["latest"] == 10
        assert "stim on" in payload["note"].lower()
        assert sorted(map(tuple, payload["targets"])) == [(-6.0, -6.0), (6.0, 6.0)]
        assert payload["limit"] >= 6.0

    def test_without_an_onset_the_whole_trial(self):
        records, rows = session(3)
        payload = panel_payload(traces_panel(), rows, [], traces=store_for(records))
        assert "whole trial" in payload["note"].lower()

    def test_from_event_and_window(self):
        records, rows = session(4)
        payload = panel_payload(
            traces_panel(from_event="GO", window_ms=30), rows, [], traces=store_for(records)
        )
        assert all(t["duration_ms"] <= 30.0 + 1e-6 for t in payload["traces"])
        assert "go" in payload["note"].lower() and "30 ms" in payload["note"]

    def test_from_event_the_record_lacks(self):
        records, rows = session(4)
        payload = panel_payload(
            traces_panel(from_event="CUE_OFF"), rows, [], traces=store_for(records)
        )
        assert payload["form"] == "empty"
        assert "cue off" in payload["message"].lower()

    def test_draws_the_most_recent_trials(self):
        records, rows = session(TRACE_TRIALS + 20)
        payload = panel_payload(traces_panel(), rows, [], traces=store_for(records))
        assert len(payload["traces"]) == TRACE_TRIALS
        assert payload["traces"][0]["trial"] == 21
        assert payload["note"].lower().startswith("most recent 100 trials")

        payload = panel_payload(
            traces_panel(rolling_window=10), rows, [], traces=store_for(records)
        )
        assert len(payload["traces"]) == 10

    def test_coloured_like_the_landing_plot(self):
        records, rows = session(12, levels=["up", "down"])
        payload = panel_payload(
            traces_panel(color_by="motion"), rows, [], traces=store_for(records)
        )
        names = [s["name"] for s in payload["series"]]
        assert names == ["down", "up"]
        assert [s["slot"] for s in payload["series"]] == [1, 2]
        by_level = {t["level"]: t["s"] for t in payload["traces"]}
        assert by_level == {"down": 0, "up": 1}

    def test_named_levels_past_three_fold(self):
        records, rows = session(12, levels=["a", "b", "c", "d"])
        payload = panel_payload(
            traces_panel(color_by="motion"), rows, [], traces=store_for(records)
        )
        assert payload["series"][-1]["muted"] is True
        assert "1 further motion level in one grey" in payload["note"]

    def test_numeric_levels_take_the_ramp(self):
        records, rows = session(9, levels=[0.1, 0.4, 0.8])
        payload = panel_payload(
            traces_panel(color_by="motion"), rows, [], traces=store_for(records)
        )
        assert [s["ramp"] for s in payload["series"]] == [0, 2, 4]

    def test_where_filters(self):
        records, rows = session(12, levels=["up", "down"])
        payload = panel_payload(
            traces_panel(where={"motion": "up"}), rows, [], traces=store_for(records)
        )
        assert len(payload["traces"]) == 6

    def test_a_wild_sample_does_not_shrink_the_paths(self):
        records, rows = session(50)
        records.append(Frame(50, 999, records[-1].t + 0.01, 4000.0, 0.0))  # 100 deg off
        payload = panel_payload(traces_panel(), rows, [], traces=store_for(records))
        assert payload["limit"] < 20
        assert "beyond the axes" in payload["note"]

    def test_empty_states(self):
        records, rows = session(2)
        none = panel_payload(traces_panel(), rows, [], traces=None)
        assert none["form"] == "empty"
        nothing = panel_payload(
            traces_panel(completed_only=True), [], [], traces=store_for(records)
        )
        assert nothing["message"] == "No completed trials yet"
        no_gaze = panel_payload(traces_panel(), rows, [], traces=store_for([]))
        assert no_gaze["message"] == "No gaze samples kept for these trials yet"

    def test_publishing_stays_cheap(self):
        records, rows = session(3000)
        store = TraceStore([], px2deg)
        live: list = []
        store._records = live
        panel = traces_panel(target_x="target_x_dva", target_y="target_y_dva")
        by_trial: dict[int, list] = {}
        for frame in records:
            by_trial.setdefault(frame.trial_index, []).append(frame)
        times = []
        for i, row in enumerate(rows):
            live.extend(by_trial[row["trial_index"]])
            store.note_onset(row["trial_index"], "STIM_ON")
            started = time.perf_counter()
            store.update()
            panel_payload(panel, rows[: i + 1], [], traces=store)
            if i > 200:
                times.append(time.perf_counter() - started)
        times.sort()
        # Comfortably inside the gap between trials; the cache means each
        # publish computes one new trial's path. The 95th percentile, so a
        # garbage-collection pause on a loaded test machine is not a failure.
        assert times[len(times) // 2] < 0.01
        assert times[int(len(times) * 0.95)] < 0.03
        assert store.frames_read == len(records)


class TestSpec:
    def test_window_fields_belong_to_traces(self):
        with pytest.raises(ValueError, match="no gaze path"):
            LiveMonitorPanel(kind="scatter", title="x", x="a", y="b", from_event="GO")
        with pytest.raises(ValueError, match="greater than 0"):
            traces_panel(window_ms=0)
        with pytest.raises(ValueError, match="name an event"):
            traces_panel(from_event=" ")

    def test_default_panel_only_with_kept_gaze(self):
        kinds = [p.kind for p in LiveMonitorSpec().resolved_panels()]
        assert "traces" in kinds
        assert "traces" not in [
            p.kind for p in LiveMonitorSpec().resolved_panels(has_gaze_traces=False)
        ]
        assert "traces" not in [
            p.kind for p in LiveMonitorSpec().resolved_panels(has_eye_tracker=False)
        ]

    def test_coloured_by_the_first_factor(self):
        panel = next(p for p in LiveMonitorSpec().resolved_panels(["motion"]) if p.kind == "traces")
        assert panel.color_by == "motion"


class TestState:
    def _state(self, gaze_traces):
        records, rows = session(5)
        return live_monitor_state(
            revision=1,
            status="running",
            identity={},
            trials=rows,
            events=[],
            spec=LiveMonitorSpec(),
            gaze_traces=gaze_traces,
        )

    def test_state_carries_the_panel(self):
        records, _ = session(5)
        state = self._state(store_for(records))
        panel = next(p for p in state["panels"] if p["kind"] == "traces")
        assert panel["section"] == "Gaze"
        assert panel["data"]["form"] == "traces"

    def test_without_kept_gaze_no_default_panel(self):
        state = self._state(None)
        assert all(p["kind"] != "traces" for p in state["panels"])


def test_runner_finds_the_gaze_response_onset():
    from alhazen.core.trial import Outcome
    from alhazen.session.runner import _gaze_response_onset
    from alhazen.task.phases.gaze import StimulusResponse

    class Plan:
        phases = [
            object(),
            StimulusResponse(
                "target", on_timeout=Outcome("TIMEOUT", completed=False), onset_event="GO_CUE"
            ),
        ]

    assert _gaze_response_onset(Plan()) == "GO_CUE"

    class KeyPlan:
        phases = [object()]

    assert _gaze_response_onset(KeyPlan()) is None
