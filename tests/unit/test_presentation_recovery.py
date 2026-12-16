"""Recovery by order: which item each recorded onset and offset edge was.

Synthetic SpikeGLX recordings (alhazen.testing.spikeglx) of a session that
shows three items per trial, with one scripted fault per fail-closed rule,
the per-presentation sample table, the photodiode comparison, and the
strobed code word decoded against the table.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest
import yaml

from alhazen.analysis.io.session import load_run
from alhazen.analysis.presentations import (
    ANCHOR_FIT,
    ANCHOR_MARKER,
    RULE_ANCHOR,
    RULE_DURATION,
    RULE_INTERVAL,
    RULE_NO_MARKER,
    RULE_OFFSET_COUNT,
    RULE_ONSET_COUNT,
    RULE_UNLISTED,
    RULE_WORD,
    PresentationOptions,
)
from alhazen.analysis.verify_recording import (
    recover_events,
    recover_presentations,
    verify_recording,
)
from alhazen.cli.main import main as cli_main
from alhazen.data.manifest import write_manifest
from alhazen.errors import DataError
from alhazen.testing.spikeglx import ClockModel, DigitalEvent, write_synthetic_spikeglx_run

NI_HZ = 5000.0
IMEC_HZ = 6000.0
BASE = "sub-s01_ses-001_run-01_task-demo"
# Recorded bits: the trial marker, the onset and the offset pulses, three
# code lines (low bit first) and their strobe.
TRIAL, ON, OFF, CODE, STROBE = 0, 1, 2, (3, 4, 5), 6
LINE = "Dev1/port0/line{}".format
# Non-uniform, so the host-to-NI fit has one answer.
TRIAL_STARTS = (1.0, 2.9, 5.3, 7.1, 9.6)
ONSETS = (0.30, 0.70, 1.15)  # after the trial's start
UP_S = 0.25
CODES = {"a": 1, "b": 2, "c": 3, "d": 4, "e": 5}
ITEMS = ("a", "b", "c", "d", "e")


@dataclass
class Scene:
    """A session and its recording, as the faults below edit them."""

    rows: list[dict[str, Any]] = field(default_factory=list)  # the presentations table
    events: list[dict[str, Any]] = field(default_factory=list)  # events.csv
    pulses: list[DigitalEvent] = field(default_factory=list)  # host-timed edges
    diode: list[float] = field(default_factory=list)  # host times of photodiode edges

    def pulse(self, bit: int, trial: int, presentation: int) -> DigitalEvent:
        """The pulse of ``bit`` planted for a presentation (1-based)."""
        t = TRIAL_STARTS[trial] + ONSETS[presentation - 1] + (UP_S if bit == OFF else 0.0)
        return next(p for p in self.pulses if p.bit == bit and abs(p.start_s - t) < 1e-9)


def scene(*, word: bool = False, level: bool = False) -> Scene:
    made = Scene()
    for trial, start in enumerate(TRIAL_STARTS):
        made.events.append({"trial": trial, "t": start, "event": "TRIAL_START"})
        made.pulses.append(DigitalEvent(bit=TRIAL, start_s=start, duration_s=0.005))
        for k, after in enumerate(ONSETS, start=1):
            item = ITEMS[(trial + k) % len(ITEMS)]
            on, off = start + after, start + after + UP_S
            payload = {"item": item, "code": CODES[item], "presentation": k, "role": "test"}
            made.events.append(
                {"trial": trial, "t": on, "event": "STIM_ON", "payload_json": json.dumps(payload)}
            )
            made.events.append(
                {"trial": trial, "t": off, "event": "STIM_OFF", "payload_json": json.dumps(payload)}
            )
            made.rows.append(
                {
                    "trial_index": trial,
                    "attempt": 1,
                    "presentation": k,
                    "item": item,
                    "code": CODES[item],
                    "role": "test",
                    "onset_s": on,
                    "offset_s": off,
                }
            )
            made.diode.append(on + 0.012)  # the panel lights 12 ms after the edge
            if level:
                made.pulses.append(DigitalEvent(bit=ON, start_s=on, duration_s=UP_S))
            else:
                made.pulses.append(DigitalEvent(bit=ON, start_s=on, duration_s=0.005))
                made.pulses.append(DigitalEvent(bit=OFF, start_s=off, duration_s=0.005))
            if word:
                made.pulses.append(DigitalEvent(bit=STROBE, start_s=on, duration_s=0.005))
                for position, bit in enumerate(CODE):
                    if CODES[item] >> position & 1:
                        made.pulses.append(DigitalEvent(bit=bit, start_s=on, duration_s=0.005))
        made.events.append({"trial": trial, "t": start + 1.6, "event": "TRIAL_END"})
    return made


def write(
    tmp_path: Path,
    made: Scene,
    *,
    word: bool = False,
    level: bool = False,
    trial_marker: bool = True,
    offsets: bool = True,
    imec: bool = False,
    diode: bool = False,
    clock: ClockModel | None = None,
    clear_on: tuple[str, ...] = ("STIM_OFF", "TRIAL_END"),
) -> tuple[Path, Path]:
    """The run folder and the SpikeGLX folder of ``made``."""
    clock = clock or ClockModel(host_to_ni_offset_s=1.5, host_to_ni_drift_ppm=60.0)
    pulses = [
        p
        for p in made.pulses
        if (trial_marker or p.bit != TRIAL) and (offsets or p.bit != OFF or level)
    ]
    synth = write_synthetic_spikeglx_run(
        tmp_path / "sglx_g0",
        duration_s=14.0,
        run_name="exp01",
        ni_rate_hz=NI_HZ,
        imec_rate_hz=IMEC_HZ,
        clock=clock,
        include_imec=imec,
        ni_sync_kind="digital",
        ni_sync_chan=15,
        host_events=pulses,
    )
    if diode:
        data = np.memmap(synth.ni_bin, dtype="<i2", mode="r+").reshape(-1, 3)
        for t in made.diode:
            start = int(round(clock.host_to_ni(t) * NI_HZ))
            data[start : start + int(0.05 * NI_HZ), 0] = 20000
        data.flush()
        del data

    lines: dict[str, int | None] = {LINE(TRIAL): TRIAL, LINE(ON): ON, LINE(OFF): OFF}
    sync: dict[str, Any] = {"backend": "nidaq", "output": "worker", "lines": lines}
    recorded: dict[str, int] = {}
    event_lines: dict[str, str] = {}
    if trial_marker:
        event_lines["TRIAL_START"], recorded["TRIAL_START"] = LINE(TRIAL), TRIAL
    if level:
        sync["event_levels"] = {"STIM_ON": {"line": LINE(ON), "clear_on": list(clear_on)}}
        recorded["STIM_ON"] = ON
    else:
        event_lines["STIM_ON"], recorded["STIM_ON"] = LINE(ON), ON
        if offsets:
            event_lines["STIM_OFF"], recorded["STIM_OFF"] = LINE(OFF), OFF
    if word:
        lines.update({LINE(bit): bit for bit in (*CODE, STROBE)})
        sync["code_word"] = {
            "lines": [LINE(bit) for bit in CODE],
            "strobe": LINE(STROBE),
            "events": {"STIM_ON": "code"},
        }
    sync.update(event_lines=event_lines, recorded_bits=recorded)

    run_dir = tmp_path / "session"
    run_dir.mkdir()
    pd.DataFrame([{"trial": 0, "outcome": "COMPLETED"}]).to_csv(
        run_dir / f"{BASE}_trials.csv", index=False
    )
    pd.DataFrame(made.events).to_csv(run_dir / f"{BASE}_events.csv", index=False)
    pd.DataFrame(columns=["trial", "frame", "t"]).to_csv(
        run_dir / f"{BASE}_frames.csv", index=False
    )
    pd.DataFrame(made.rows).to_csv(run_dir / f"{BASE}_presentations.csv", index=False)
    snapshot = {"config": {"rig": {"devices": {"sync": sync}}}}
    (run_dir / "config_snapshot.yaml").write_text(yaml.safe_dump(snapshot), encoding="utf-8")
    write_manifest(run_dir, run_dir / "manifest.yaml")
    return run_dir, synth.run_dir


def without_presentations(made: Scene, trial: int) -> Scene:
    """``made`` with ``trial`` showing nothing: its rows, its STIM events and
    their pulses are gone; its TRIAL_START, TRIAL_END and marker stay."""
    start, stop = TRIAL_STARTS[trial], TRIAL_STARTS[trial] + 1.6
    made.rows = [r for r in made.rows if r["trial_index"] != trial]
    made.events = [
        e for e in made.events if not (e["trial"] == trial and e["event"].startswith("STIM_"))
    ]
    made.pulses = [p for p in made.pulses if p.bit == TRIAL or not start < p.start_s < stop]
    return made


def recover(tmp_path, made, options: PresentationOptions | None = None, **kwargs):
    run_dir, sglx = write(tmp_path, made, **kwargs)
    return recover_presentations(run_dir, sglx, options=options)


def faults_of(recovery) -> dict[int, list[str]]:
    return {t.trial_index: [f.rule for f in t.faults] for t in recovery.failed}


def only_trial_fails(recovery, trial: int, rule: str) -> None:
    """Trial ``trial`` is withheld for ``rule`` and every other trial is whole."""
    assert set(faults_of(recovery)) == {trial}, faults_of(recovery)
    assert rule in faults_of(recovery)[trial]
    frame = recovery.frame()
    assert trial not in set(frame["trial_index"]), "no identity for a trial that failed"
    assert len(frame) == 3 * (len(TRIAL_STARTS) - 1)
    for other in set(range(len(TRIAL_STARTS))) - {trial}:
        assert list(frame.loc[frame["trial_index"] == other, "presentation"]) == [1, 2, 3]


class TestTheSampleTable:
    def test_every_edge_gets_its_row_and_its_samples(self, tmp_path):
        clock = ClockModel(host_to_ni_offset_s=1.5, host_to_ni_drift_ppm=60.0)
        made = scene()
        recovery = recover(tmp_path, made, clock=clock)
        assert recovery.ok and not recovery.failed and not recovery.stray_onset_samples
        frame = recovery.frame()
        assert len(frame) == 15 and list(frame.columns[:8]) == [
            "trial_index",
            "attempt",
            "presentation",
            "item",
            "code",
            "role",
            "onset_s",
            "offset_s",
        ]
        for row, listed in zip(frame.to_dict("records"), made.rows, strict=True):
            assert (row["trial_index"], row["presentation"], row["item"], row["code"]) == (
                listed["trial_index"],
                listed["presentation"],
                listed["item"],
                listed["code"],
            )
            on = round(clock.host_to_ni(listed["onset_s"]) * NI_HZ)
            off = round(clock.host_to_ni(listed["offset_s"]) * NI_HZ)
            assert abs(row["nidq_onset_sample"] - on) <= 1
            assert abs(row["nidq_offset_sample"] - off) <= 1
            assert row["nidq_onset_s"] == pytest.approx(row["nidq_onset_sample"] / NI_HZ)
        assert all(t.anchor == ANCHOR_MARKER and t.ok for t in recovery.trials)

    def test_imec_samples_go_through_the_observed_sync_edges(self, tmp_path):
        clock = ClockModel(
            host_to_ni_offset_s=1.5,
            host_to_ni_drift_ppm=60.0,
            ni_to_imec_offset_s=0.02,
            ni_to_imec_drift_ppm=150.0,
        )
        recovery = recover(tmp_path, scene(), clock=clock, imec=True)
        frame = recovery.frame()
        assert recovery.ok and recovery.streams == ("imec0",)
        for row in frame.to_dict("records"):
            for edge in ("onset", "offset"):
                expected = round(clock.ni_to_imec(row[f"nidq_{edge}_sample"] / NI_HZ) * IMEC_HZ)
                assert abs(row[f"imec0_{edge}_sample"] - expected) <= 1
                assert row[f"imec0_{edge}_s"] == pytest.approx(
                    row[f"imec0_{edge}_sample"] / IMEC_HZ
                )

    def test_without_a_recorded_trial_marker_trials_are_anchored_by_the_clock_fit(self, tmp_path):
        recovery = recover(tmp_path, scene(), trial_marker=False)
        assert recovery.ok and recovery.trial_bit is None and len(recovery.rows) == 15
        assert all(t.anchor == ANCHOR_FIT for t in recovery.trials)

    def test_an_offset_line_that_is_not_recorded_leaves_the_offset_columns_empty(self, tmp_path):
        recovery = recover(tmp_path, scene(), offsets=False)
        frame = recovery.frame()
        assert recovery.ok and frame["nidq_offset_sample"].isna().all()
        assert any("not recorded" in note for note in recovery.notes)

    def test_a_level_gives_onset_on_its_rise_and_offset_on_its_fall(self, tmp_path):
        clock = ClockModel(host_to_ni_offset_s=1.5, host_to_ni_drift_ppm=60.0)
        made = scene(level=True)
        recovery = recover(tmp_path, made, level=True, clock=clock)
        assert recovery.ok and "fall of the STIM_ON level" in recovery.offset_source
        for row, listed in zip(recovery.frame().to_dict("records"), made.rows, strict=True):
            off = round(clock.host_to_ni(listed["offset_s"]) * NI_HZ)
            assert abs(row["nidq_offset_sample"] - off) <= 1

    def test_an_item_left_up_at_the_trials_end_has_no_offset(self, tmp_path):
        made = scene()
        made.rows[2]["offset_s"] = None
        made.pulses.remove(made.pulse(OFF, 0, 3))
        made.events = [
            e for e in made.events if not (e["event"] == "STIM_OFF" and e["t"] == 1.0 + 1.15 + UP_S)
        ]
        recovery = recover(tmp_path, made)
        frame = recovery.frame()
        assert recovery.ok and pd.isna(frame.loc[2, "nidq_offset_sample"])
        assert frame["nidq_offset_sample"].notna().sum() == 14


class TestFailClosed:
    """One scripted fault per rule. The trial is reported and withheld; the
    trials around it keep their rows, unshifted."""

    def test_a_missing_onset_pulse(self, tmp_path):
        made = scene()
        made.pulses.remove(made.pulse(ON, 2, 2))
        recovery = recover(tmp_path, made)
        only_trial_fails(recovery, 2, RULE_ONSET_COUNT)
        (trial,) = recovery.failed
        assert (trial.n_table, trial.n_onsets) == (3, 2) and "1 missing" in trial.faults[0].detail

    def test_an_extra_onset_pulse(self, tmp_path):
        made = scene()
        made.pulses.append(DigitalEvent(bit=ON, start_s=TRIAL_STARTS[1] + 0.5, duration_s=0.005))
        recovery = recover(tmp_path, made)
        only_trial_fails(recovery, 1, RULE_ONSET_COUNT)
        assert "1 extra" in recovery.failed[0].faults[0].detail

    def test_two_onsets_merged_into_one_pulse(self, tmp_path):
        made = scene()
        first, second = made.pulse(ON, 3, 1), made.pulse(ON, 3, 2)
        made.pulses.remove(first)
        made.pulses.remove(second)
        # One pulse from the first rise to the second's fall.
        made.pulses.append(
            DigitalEvent(
                bit=ON, start_s=first.start_s, duration_s=second.start_s - first.start_s + 0.005
            )
        )
        recovery = recover(tmp_path, made)
        only_trial_fails(recovery, 3, RULE_ONSET_COUNT)
        assert "may have merged" in recovery.failed[0].faults[0].detail

    def test_a_count_mismatch_from_the_tables_side(self, tmp_path):
        made = scene()
        made.rows.insert(
            6, {**made.rows[5], "presentation": 4, "onset_s": made.rows[5]["onset_s"] + 0.2}
        )
        made.rows[6]["offset_s"] = made.rows[6]["onset_s"] + 0.1
        recovery = recover(tmp_path, made)
        only_trial_fails(recovery, 1, RULE_ONSET_COUNT)

    def test_a_missing_offset_pulse(self, tmp_path):
        made = scene()
        made.pulses.remove(made.pulse(OFF, 4, 1))
        recovery = recover(tmp_path, made)
        only_trial_fails(recovery, 4, RULE_OFFSET_COUNT)

    def test_an_inter_onset_interval_that_disagrees_with_the_session_clock(self, tmp_path):
        made = scene()
        late = made.pulse(ON, 0, 2)
        made.pulses[made.pulses.index(late)] = DigitalEvent(
            bit=ON, start_s=late.start_s + 0.010, duration_s=0.005
        )
        recovery = recover(tmp_path, made)
        only_trial_fails(recovery, 0, RULE_INTERVAL)
        details = " ".join(f.detail for f in recovery.failed[0].faults)
        assert "onset 1 to 2" in details and "tolerance 4 ms" in details

    def test_the_tolerance_is_what_was_stated(self, tmp_path):
        made = scene()
        late = made.pulse(ON, 0, 2)
        made.pulses[made.pulses.index(late)] = DigitalEvent(
            bit=ON, start_s=late.start_s + 0.010, duration_s=0.005
        )
        # 10 ms late passes a 15 ms tolerance; the duration rule sees it too.
        recovery = recover(tmp_path, made, PresentationOptions(tolerance_ms=15.0))
        assert recovery.ok and len(recovery.rows) == 15

    def test_a_duration_that_disagrees_with_the_session_clock(self, tmp_path):
        made = scene()
        late = made.pulse(OFF, 1, 3)
        made.pulses[made.pulses.index(late)] = DigitalEvent(
            bit=OFF, start_s=late.start_s + 0.030, duration_s=0.005
        )
        recovery = recover(tmp_path, made)
        only_trial_fails(recovery, 1, RULE_DURATION)

    def test_a_lone_onset_in_the_wrong_place_is_caught_by_the_anchor(self, tmp_path):
        """One presentation per trial has no interval to check: a pulse that
        is not where the session clock puts it after the trial marker must
        still withhold the trial."""
        made = scene()
        made.rows = [r for r in made.rows if r["presentation"] == 1]
        made.events = [
            e
            for e in made.events
            if e["event"] in ("TRIAL_START", "TRIAL_END")
            or json.loads(e["payload_json"])["presentation"] == 1
        ]
        keep = {round(start + ONSETS[0], 6) for start in TRIAL_STARTS}
        made.pulses = [
            p
            for p in made.pulses
            if p.bit == TRIAL or round(p.start_s - (UP_S if p.bit == OFF else 0), 6) in keep
        ]
        moved = made.pulse(ON, 2, 1)
        made.pulses[made.pulses.index(moved)] = DigitalEvent(
            bit=ON, start_s=moved.start_s + 0.060, duration_s=0.005
        )
        recovery = recover(tmp_path, made)
        assert set(faults_of(recovery)) == {2} and RULE_ANCHOR in faults_of(recovery)[2]
        assert list(recovery.frame()["trial_index"]) == [0, 1, 3, 4]

    def test_a_missing_trial_marker_fails_its_trial_and_shifts_no_other(self, tmp_path):
        made = scene()
        made.pulses.remove(next(p for p in made.pulses if p.bit == TRIAL and p.start_s == 5.3))
        recovery = recover(tmp_path, made)
        only_trial_fails(recovery, 2, RULE_NO_MARKER)

    def test_edges_in_a_trial_the_table_does_not_list(self, tmp_path):
        made = scene()
        made.rows = [r for r in made.rows if r["trial_index"] != 3]
        recovery = recover(tmp_path, made)
        assert faults_of(recovery) == {3: [RULE_UNLISTED]}
        assert len(recovery.rows) == 12

    def test_an_onset_edge_outside_every_trial_is_assigned_to_nothing(self, tmp_path):
        made = scene()
        made.pulses.append(DigitalEvent(bit=ON, start_s=0.4, duration_s=0.005))
        recovery = recover(tmp_path, made)
        assert not recovery.ok and len(recovery.stray_onset_samples) == 1
        assert not recovery.failed and len(recovery.rows) == 15

    def test_an_offset_edge_before_the_first_trial_is_assigned_to_nothing(self, tmp_path):
        made = scene()
        made.pulses.append(DigitalEvent(bit=OFF, start_s=0.8, duration_s=0.005))
        recovery = recover(tmp_path, made)
        assert not recovery.ok and len(recovery.stray_offset_samples) == 1
        assert not recovery.stray_onset_samples
        # No trial is to blame, so every trial keeps its identities.
        assert not recovery.failed and len(recovery.rows) == 15
        assert recovery.to_dict()["stray_offset_samples"] == list(recovery.stray_offset_samples)
        assert "Offset edges outside every trial**: 1" in "\n".join(recovery.render_markdown())

    def test_an_offset_edge_after_the_session_is_assigned_to_nothing(self, tmp_path):
        made = scene()
        made.pulses.append(DigitalEvent(bit=OFF, start_s=12.0, duration_s=0.005))
        recovery = recover(tmp_path, made)
        assert not recovery.ok and len(recovery.stray_offset_samples) == 1
        assert not recovery.failed and len(recovery.rows) == 15

    def test_an_offset_edge_in_a_trial_with_no_presentation(self, tmp_path):
        made = without_presentations(scene(), 2)
        clean = recover(tmp_path / "clean", made)
        assert clean.ok and len(clean.rows) == 12, "a trial that showed nothing is no fault"
        made.pulses.append(DigitalEvent(bit=OFF, start_s=TRIAL_STARTS[2] + 0.4, duration_s=0.005))
        recovery = recover(tmp_path / "stray", made)
        assert faults_of(recovery) == {2: [RULE_UNLISTED]}
        (failed,) = recovery.failed
        assert failed.n_table == 0 and failed.n_onsets == 0 and failed.n_offsets == 1
        assert "1 offset edge(s)" in failed.faults[0].detail
        # The trials on either side keep their identities.
        frame = recovery.frame()
        assert len(frame) == 12
        for other in (0, 1, 3, 4):
            assert list(frame.loc[frame["trial_index"] == other, "presentation"]) == [1, 2, 3]

    def test_an_extra_offset_pulse_in_a_listed_trial(self, tmp_path):
        made = scene()
        made.pulses.append(DigitalEvent(bit=OFF, start_s=TRIAL_STARTS[1] + 1.5, duration_s=0.005))
        only_trial_fails(recover(tmp_path, made), 1, RULE_OFFSET_COUNT)

    def test_a_level_that_falls_with_no_offset_in_the_table(self, tmp_path):
        # The item was left up (no offset flip stamped), and STIM_OFF is the
        # only thing that lowers the level: a fall inside the trial is an
        # offset edge the table does not have.
        made = scene(level=True)
        made.rows[5]["offset_s"] = None
        recovery = recover(tmp_path, made, level=True, clear_on=("STIM_OFF",))
        only_trial_fails(recovery, 1, RULE_OFFSET_COUNT)
        assert "an extra offset edge" in recovery.failed[0].faults[0].detail

    def test_a_level_another_event_lowers_may_fall_with_no_offset(self, tmp_path):
        # Here TRIAL_END clears the level too, so the fall of an item left
        # up is that, not an offset: the row is kept, with no offset sample.
        made = scene(level=True)
        made.rows[5]["offset_s"] = None
        recovery = recover(tmp_path, made, level=True)
        frame = recovery.frame()
        assert recovery.ok and len(frame) == 15
        assert pd.isna(frame.loc[5, "nidq_offset_sample"])
        assert frame["nidq_offset_sample"].notna().sum() == 14
        assert any("also cleared by TRIAL_END" in note for note in recovery.notes)

    def test_a_level_left_up_that_falls_after_its_trial_has_no_offset(self, tmp_path):
        # Left up past the trial's end and lowered 0.1 s into the next trial,
        # before that trial's first onset: no offset of the trial it rose in.
        made = scene(level=True)
        made.rows[2]["offset_s"] = None
        up = made.pulse(ON, 0, 3)
        made.pulses[made.pulses.index(up)] = DigitalEvent(
            bit=ON, start_s=up.start_s, duration_s=TRIAL_STARTS[1] + 0.1 - up.start_s
        )
        recovery = recover(tmp_path, made, level=True, clear_on=("STIM_OFF",))
        frame = recovery.frame()
        assert recovery.ok and len(frame) == 15
        assert pd.isna(frame.loc[2, "nidq_offset_sample"])

    def test_a_level_whose_offset_is_in_the_table_and_falls_after_its_trial(self, tmp_path):
        made = scene(level=True)
        up = made.pulse(ON, 0, 3)
        made.pulses[made.pulses.index(up)] = DigitalEvent(
            bit=ON, start_s=up.start_s, duration_s=TRIAL_STARTS[1] + 0.1 - up.start_s
        )
        recovery = recover(tmp_path, made, level=True)
        only_trial_fails(recovery, 0, RULE_OFFSET_COUNT)
        assert "falls only after the trial's window ends" in recovery.failed[0].faults[0].detail

    def test_several_bad_trials_are_each_reported(self, tmp_path):
        made = scene()
        made.pulses.remove(made.pulse(ON, 0, 1))
        made.pulses.remove(made.pulse(OFF, 4, 3))
        recovery = recover(tmp_path, made)
        assert faults_of(recovery) == {0: [RULE_ONSET_COUNT], 4: [RULE_OFFSET_COUNT]}
        assert sorted(set(recovery.frame()["trial_index"])) == [1, 2, 3]


class TestPhotodiode:
    def test_the_onset_from_the_photodiode_and_the_difference(self, tmp_path):
        options = PresentationOptions(photodiode_channel=0)
        recovery = recover(tmp_path, scene(), options, diode=True)
        frame = recovery.frame()
        assert recovery.ok and recovery.photodiode["n_matched"] == 15
        assert recovery.photodiode["n_unmatched"] == 0
        assert recovery.photodiode["median_ms"] == pytest.approx(12.0, abs=0.3)
        assert frame["photodiode_minus_onset_ms"].to_numpy() == pytest.approx(12.0, abs=0.3)
        lag_samples = frame["photodiode_onset_sample"] - frame["nidq_onset_sample"]
        assert (lag_samples - 0.012 * NI_HZ).abs().max() <= 1

    def test_an_onset_with_no_photodiode_edge_is_counted_not_guessed(self, tmp_path):
        made = scene()
        del made.diode[4]
        options = PresentationOptions(photodiode_channel=0, photodiode_max_abs_ms=30.0)
        recovery = recover(tmp_path, made, options, diode=True)
        frame = recovery.frame()
        assert recovery.photodiode["n_unmatched"] == 1
        assert pd.isna(frame.loc[4, "photodiode_onset_sample"])
        assert frame["photodiode_onset_sample"].notna().sum() == 14

    def test_no_photodiode_columns_unless_asked(self, tmp_path):
        recovery = recover(tmp_path, scene())
        assert recovery.photodiode is None
        assert not [c for c in recovery.frame().columns if c.startswith("photodiode")]


class TestCodeWord:
    def test_the_decoded_word_agrees_with_the_table(self, tmp_path):
        recovery = recover(tmp_path, scene(word=True), word=True)
        assert recovery.ok
        assert recovery.code_word["decoded"] and recovery.code_word["n_agree"] == 15
        assert recovery.code_word["n_disagree"] == 0
        frame = recovery.frame()
        assert list(frame["word"]) == list(frame["code"])

    def test_a_word_that_disagrees_withholds_its_trial(self, tmp_path):
        made = scene(word=True)
        # Presentation 2 of trial 1 is item "d", code 4 (bit 2): drop its
        # only code line, so the recording says 0.
        target = TRIAL_STARTS[1] + ONSETS[1]
        made.pulses = [
            p for p in made.pulses if not (p.bit in CODE and abs(p.start_s - target) < 1e-9)
        ]
        recovery = recover(tmp_path, made, word=True)
        only_trial_fails(recovery, 1, RULE_WORD)
        assert recovery.code_word["n_disagree"] == 1
        assert "recorded word is 0, the table's code is 4" in recovery.failed[0].faults[0].detail

    def test_a_missing_strobe_withholds_its_trial(self, tmp_path):
        made = scene(word=True)
        target = TRIAL_STARTS[3] + ONSETS[0]
        made.pulses = [
            p for p in made.pulses if not (p.bit == STROBE and abs(p.start_s - target) < 1e-9)
        ]
        recovery = recover(tmp_path, made, word=True)
        only_trial_fails(recovery, 3, RULE_WORD)
        assert "no strobe" in recovery.failed[0].faults[0].detail

    def test_a_run_without_a_word_has_no_word_column(self, tmp_path):
        recovery = recover(tmp_path, scene())
        assert recovery.code_word is None and "word" not in recovery.frame().columns


class TestVerifyRecording:
    def test_without_the_option_the_report_is_as_before(self, tmp_path):
        run_dir, sglx = write(tmp_path, scene())
        report = verify_recording(run_dir, sglx)
        assert report.presentations is None and "presentations" not in report.to_dict()
        assert "Presentations" not in report.render_markdown()
        report.save(tmp_path / "out")
        assert sorted(p.name for p in (tmp_path / "out").iterdir()) == ["report.json", "report.md"]

    def test_a_bad_trial_fails_the_verdict_and_names_the_trial(self, tmp_path):
        made = scene()
        made.pulses.remove(made.pulse(ON, 2, 2))
        run_dir, sglx = write(tmp_path, made)
        report = verify_recording(run_dir, sglx, presentations=PresentationOptions())
        assert report.verdict == "FAIL"
        kinds = [m for m in report.mismatches if m.kind == "presentation"]
        assert len(kinds) == 1 and kinds[0].trial == 2
        assert "no identity emitted" in kinds[0].detail
        text = report.render_markdown()
        assert "Trials reconciled**: 4 / 5" in text and "onset_count" in text

    def test_recover_events_is_unchanged(self, tmp_path):
        run_dir, sglx = write(tmp_path, scene())
        result = recover_events(load_run(run_dir), sglx)
        assert result.counts_per_event["STIM_ON"]["matched"] == 15

    def test_no_table_is_said_plainly(self, tmp_path):
        run_dir, sglx = write(tmp_path, scene())
        (run_dir / f"{BASE}_presentations.csv").unlink()
        with pytest.raises(DataError, match="needs the session.s presentation table"):
            recover_presentations(run_dir, sglx, verify_manifest=False)

    def test_a_table_missing_a_contract_column_is_refused(self, tmp_path):
        made = scene()
        for row in made.rows:
            del row["code"]
        run_dir, sglx = write(tmp_path, made)
        with pytest.raises(DataError, match="no column code"):
            recover_presentations(run_dir, sglx)

    def test_an_onset_event_with_no_line_is_refused(self, tmp_path):
        run_dir, sglx = write(tmp_path, scene())
        with pytest.raises(DataError, match="FLASH_ON is not in this run's recording"):
            recover_presentations(
                run_dir, sglx, options=PresentationOptions(onset_event="FLASH_ON")
            )

    def test_the_cli_writes_the_table_and_the_report(self, tmp_path, capsys):
        made = scene()
        made.pulses.remove(made.pulse(ON, 0, 3))
        run_dir, sglx = write(tmp_path, made, diode=True)
        out = tmp_path / "out"
        code = cli_main(
            [
                "verify-recording",
                str(run_dir),
                str(sglx),
                "--presentations",
                "--photodiode-channel",
                "0",
                "--out-dir",
                str(out),
            ]
        )
        assert code == 1  # a trial did not reconcile
        printed = capsys.readouterr().out
        assert "Presentations (recovery by order)" in printed
        table = pd.read_csv(out / f"{BASE}_presentation_samples.csv")
        assert len(table) == 12 and 0 not in set(table["trial_index"])
        assert {"nidq_onset_sample", "nidq_offset_s", "photodiode_minus_onset_ms"} <= set(
            table.columns
        )
        report = json.loads((out / "report.json").read_text())
        section = report["presentations"]
        assert section["n_trials_reconciled"] == 4 and section["n_presentations_withheld"] == 3
        assert section["trials"][0]["faults"][0]["rule"] == RULE_ONSET_COUNT

    @pytest.mark.parametrize("where", ["before the first trial", "in a trial with nothing shown"])
    def test_a_stray_offset_edge_fails_the_verdict_and_the_cli(self, tmp_path, capsys, where):
        made = scene()
        if where == "before the first trial":
            made.pulses.append(DigitalEvent(bit=OFF, start_s=0.8, duration_s=0.005))
            kept, said = 15, "lie outside every trial"
        else:
            made = without_presentations(made, 2)
            made.pulses.append(
                DigitalEvent(bit=OFF, start_s=TRIAL_STARTS[2] + 0.4, duration_s=0.005)
            )
            kept, said = 12, "[unlisted_edges] 1 offset edge(s)"
        run_dir, sglx = write(tmp_path, made)
        report = verify_recording(run_dir, sglx, presentations=PresentationOptions())
        assert report.verdict == "FAIL"
        (mismatch,) = [m for m in report.mismatches if m.kind == "presentation"]
        assert said in mismatch.detail
        out = tmp_path / "out"
        code = cli_main(
            ["verify-recording", str(run_dir), str(sglx), "--presentations", "--out-dir", str(out)]
        )
        assert code == 1
        capsys.readouterr()
        assert json.loads((out / "report.json").read_text())["presentations"]["ok"] is False
        # The fault withholds nothing from the trials that did reconcile.
        assert len(pd.read_csv(out / f"{BASE}_presentation_samples.csv")) == kept

    def test_the_cli_passes_a_clean_session(self, tmp_path, capsys):
        run_dir, sglx = write(tmp_path, scene())
        out = tmp_path / "out"
        code = cli_main(
            ["verify-recording", str(run_dir), str(sglx), "--presentations", "--out-dir", str(out)]
        )
        assert code == 0
        assert len(pd.read_csv(out / f"{BASE}_presentation_samples.csv")) == 15
