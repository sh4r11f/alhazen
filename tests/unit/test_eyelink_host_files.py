"""The EyeLink Host PC's EDF names: one per connect, earlier files left alone.

Synthetic throughout: the simulated Host PC of fake_sdk, whose disk replaces
a file that is opened again without an error, as the real one does. A test
that asserts ``disk.replaced == []`` is asserting no EDF was overwritten.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from alhazen.config.models import DevicesConfig, DisplayConfig, EyeTrackerConfig, RigConfig
from alhazen.devices.eyetracker import host_file_marker, host_files, make_tracker
from alhazen.devices.eyetracker.eyelink import (
    EyeLinkDataFileError,
    EyeLinkTracker,
    HostFileNotRecovered,
)
from alhazen.errors import TrackerError
from alhazen.session import checks
from alhazen.testing import FakeClock
from fake_sdk import install_fake_pylink
from support import MONITOR, SCREEN

CFG = EyeTrackerConfig(backend="eyelink")


class WallClock:
    """The computer's clock, as host_files reads it (seconds, UTC)."""

    def __init__(self, start: float = host_files.NAME_EPOCH_S + 200_000_000) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def wall(monkeypatch) -> WallClock:
    clock = WallClock()
    monkeypatch.setattr(host_files, "_wall_time", clock)
    return clock


@pytest.fixture
def sdk(monkeypatch, wall):
    return install_fake_pylink(monkeypatch, FakeClock(start=10.0))


def tracker_on(sdk, data_root: Path | None, cfg: EyeTrackerConfig = CFG, **kw) -> EyeLinkTracker:
    return make_tracker(cfg, None, SCREEN, sdk.clock, data_root=data_root, **kw)


def session(sdk, wall, data_root: Path, destination: Path, *, transfer: str = "ok", edf=b"EDF"):
    """One session from connect to shutdown; the tracker and the error, if any."""
    tracker = tracker_on(sdk, data_root)
    tracker.expect_recording(destination)
    tracker.connect()
    host = sdk.hosts[-1]
    host.edf_bytes = edf
    host.transfer = transfer
    tracker.start_trial(1, "attempt 1")
    tracker.stop_trial()
    destination.parent.mkdir(parents=True, exist_ok=True)
    error: TrackerError | None = None
    try:
        tracker.shutdown(destination)
    except TrackerError as e:
        error = e
    wall.now += 60
    return tracker, error


def records(data_root: Path) -> dict[str, dict]:
    folder = data_root / "eyelink" / host_files.RECORDS_DIR
    return {p.stem: json.loads(p.read_text()) for p in sorted(folder.glob("*.json"))}


def legacy_marker(data_root: Path, destination: Path | None, **fields) -> Path:
    """The marker review 2.3 wrote, byte for byte its format."""
    marker = host_file_marker(data_root, CFG)
    marker.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "host_file": "alhazen.EDF",
        "state": "not retrieved",
        "destination": str(destination) if destination else None,
        "why": "EyeLink EDF 'alhazen.EDF' was not retrieved: the transfer answered 0",
        "when": "2026-11-30T10:00:00+00:00",
        **fields,
    }
    marker.write_text(json.dumps(record, sort_keys=True) + "\n", encoding="utf-8")
    return marker


class TestNames:
    def test_a_name_is_within_the_documented_limits(self, wall):
        name = host_files.session_name("alhazen.EDF", int(wall.now) - host_files.NAME_EPOCH_S)
        stem, _, ext = name.partition(".")
        assert ext == "EDF" and len(stem) == 8 and stem.isascii() and stem.isalnum()
        assert stem.startswith("AL") and stem == stem.upper()

    @pytest.mark.parametrize("configured", ["a.EDF", "ab.edf", "sub01.EDF", "ABCDEFGH.EDF"])
    def test_every_configured_name_gives_a_legal_one(self, configured):
        for seconds in (0, 36**6 - 1):
            stem = host_files.session_name(configured, seconds).partition(".")[0]
            assert 7 <= len(stem) <= 8 and stem.isalnum()

    def test_a_name_the_host_pc_cannot_hold_is_refused_when_the_rig_is_loaded(self):
        with pytest.raises(ValueError) as excinfo:
            EyeTrackerConfig(backend="eyelink", edf_host_filename="été.EDF")
        assert (
            "edf_host_filename 'été.EDF' must be 8.3 format for the EyeLink Host PC: at most "
            "8 ASCII letters or digits plus '.EDF'"
        ) in str(excinfo.value)

    def test_a_clock_outside_the_range_is_refused_not_wrapped(self):
        for seconds in (-1, 36**6):
            with pytest.raises(host_files.NoFreeHostFileName, match="clock"):
                host_files.session_name("alhazen.EDF", seconds)

    def test_a_check_name_is_never_a_session_name(self):
        for configured in ("a.EDF", "alhazen.EDF"):
            session_stem = host_files.session_name(configured, 5).partition(".")[0]
            for name in host_files.check_names(configured):
                assert len(name.partition(".")[0]) < len(session_stem)

    def test_each_connect_opens_a_name_of_its_own_and_never_the_configured_one(
        self, sdk, wall, tmp_path
    ):
        names = []
        for n in range(3):
            tracker, error = session(sdk, wall, tmp_path, tmp_path / f"run{n}" / "run.edf")
            assert error is None
            names.append(tracker.host_file)
        assert len({name.casefold() for name in names}) == 3
        assert "alhazen.edf" not in {name.casefold() for name in names}
        assert sdk.disk.opened == names
        assert sdk.disk.replaced == []

    def test_the_name_is_on_the_runs_record_of_the_tracker(self, sdk, wall, tmp_path):
        tracker = tracker_on(sdk, tmp_path)
        tracker.connect()
        reported = tracker.reported_settings()
        # Chosen by alhazen, not read back: never among the device's answers.
        assert reported.applied["edf_host_file"] == tracker.host_file
        assert "edf_host_file" in reported.not_reported
        assert "edf_host_file" not in reported.values

    def test_a_rig_with_no_data_root_still_opens_a_new_name(self, sdk, wall):
        first = tracker_on(sdk, None)
        first.connect()
        first.shutdown(None)
        wall.now += 1
        second = tracker_on(sdk, None)
        second.connect()
        assert first.host_file != second.host_file
        assert sdk.disk.replaced == []


class TestATransferFailureFollowedByAnotherSession:
    def test_the_next_session_warns_and_records_under_another_name(
        self, sdk, wall, tmp_path, caplog
    ):
        lost_to = tmp_path / "run1" / "run.edf"
        lost, error = session(
            sdk, wall, tmp_path, lost_to, transfer="cancelled", edf=b"FIRST RECORDING"
        )
        assert isinstance(error, EyeLinkDataFileError)
        assert f"'{lost.host_file}' was not retrieved" in str(error)
        before = records(tmp_path)
        assert before[lost.host_file]["state"] == "not retrieved"
        assert before[lost.host_file]["destination"] == str(lost_to)

        with caplog.at_level(logging.WARNING):
            later, error = session(sdk, wall, tmp_path, tmp_path / "run2" / "run.edf")
        assert error is None
        # Warned of by the name it has on the Host PC, and where it belongs.
        warning = "\n".join(r.getMessage() for r in caplog.records if r.levelno == logging.WARNING)
        assert f"'{lost.host_file}'" in warning and str(lost_to) in warning
        assert [f.name for f in later.unrecovered_host_files] == [lost.host_file]
        # A different name; the earlier recording is as it was left.
        assert later.host_file.casefold() != lost.host_file.casefold()
        assert sdk.disk.holds(lost.host_file) == b"FIRST RECORDING"
        assert sdk.disk.replaced == []
        # Nothing asked the Host PC for the earlier file.
        assert sdk.disk.received == [lost.host_file, later.host_file]
        # Its record is unchanged; the later session's own is gone.
        assert records(tmp_path) == before
        assert (tmp_path / "run2" / "run.edf").read_bytes() == b"EDF"

    def test_several_stay_on_record_across_restarts(self, sdk, wall, tmp_path, caplog):
        lost = [
            session(sdk, wall, tmp_path, tmp_path / f"run{n}" / "run.edf", transfer="cancelled")[0]
            for n in range(3)
        ]
        names = [t.host_file for t in lost]
        assert sorted(records(tmp_path)) == sorted(names)
        with caplog.at_level(logging.WARNING):
            fresh = tracker_on(sdk, tmp_path)  # a new process: nothing but the files
            fresh.connect()
        assert [f.name for f in fresh.unrecovered_host_files] == names
        for name in names:
            assert f"'{name}'" in caplog.text
        assert fresh.host_file not in names
        assert sdk.disk.replaced == []

    def test_a_session_that_died_is_on_record_with_its_run(self, sdk, wall, tmp_path, caplog):
        died = tracker_on(sdk, tmp_path)
        died.expect_recording(tmp_path / "run1" / "run.edf")
        died.connect()  # and then the process died
        record = records(tmp_path)[died.host_file]
        assert record["state"] == "open"
        assert record["destination"] == str(tmp_path / "run1" / "run.edf")
        wall.now += 60
        with caplog.at_level(logging.WARNING):
            _, error = session(sdk, wall, tmp_path, tmp_path / "run2" / "run.edf")
        assert error is None
        assert f"'{died.host_file}'" in caplog.text
        assert str(tmp_path / "run1" / "run.edf") in caplog.text
        assert "has not closed it" in caplog.text
        assert list(records(tmp_path)) == [died.host_file]

    def test_an_unknown_destination_is_said_to_be_unknown(self, sdk, wall, tmp_path, caplog):
        died = tracker_on(sdk, tmp_path)
        died.connect()  # no run told it where its EDF goes
        wall.now += 60
        with caplog.at_level(logging.WARNING):
            tracker_on(sdk, tmp_path).connect()
        assert f"'{died.host_file}'" in caplog.text
        assert "Where it belongs is not recorded" in caplog.text

    def test_a_record_that_cannot_be_read_is_kept_and_named(self, sdk, wall, tmp_path, caplog):
        lost, _ = session(sdk, wall, tmp_path, tmp_path / "run1" / "run.edf", transfer="nothing")
        path = tmp_path / "eyelink" / host_files.RECORDS_DIR / f"{lost.host_file}.json"
        path.write_text("not json")
        with caplog.at_level(logging.WARNING):
            later = tracker_on(sdk, tmp_path)
            later.connect()
        assert f"'{lost.host_file}'" in caplog.text
        assert "Where it belongs is not recorded" in caplog.text
        assert path.read_text() == "not json"
        assert later.host_file != lost.host_file


class TestCollisions:
    def test_a_clock_set_back_does_not_reuse_a_name_still_on_the_host(self, sdk, wall, tmp_path):
        start = wall.now
        lost, _ = session(sdk, wall, tmp_path, tmp_path / "run1" / "run.edf", transfer="cancelled")
        wall.now = start  # the same second again
        again, error = session(sdk, wall, tmp_path, tmp_path / "run2" / "run.edf")
        assert error is None
        assert again.host_file != lost.host_file
        assert sdk.disk.replaced == []

    def test_names_are_compared_as_the_host_compares_them(self, sdk, wall, tmp_path):
        # A record under the name this second would give, in lower case and
        # outside the records folder's own naming: a review 2.3 marker.
        would_be = host_files.session_name("alhazen.EDF", int(wall.now) - host_files.NAME_EPOCH_S)
        sdk.disk.open(would_be.lower())
        sdk.disk.write(would_be.lower(), b"OLD")
        legacy_marker(tmp_path, None, host_file=would_be.lower())
        tracker = tracker_on(sdk, tmp_path)
        tracker.connect()
        assert tracker.host_file.casefold() != would_be.casefold()
        assert sdk.disk.holds(would_be) == b"OLD"
        assert sdk.disk.replaced == []

    def test_a_record_file_already_there_is_never_reused(self, sdk, wall, tmp_path):
        would_be = host_files.session_name("alhazen.EDF", int(wall.now) - host_files.NAME_EPOCH_S)
        folder = tmp_path / "eyelink" / host_files.RECORDS_DIR
        folder.mkdir(parents=True)
        (folder / f"{would_be}.json").write_text("")  # reserved by another process
        tracker = tracker_on(sdk, tmp_path)
        tracker.connect()
        assert tracker.host_file != would_be
        assert (folder / f"{would_be}.json").read_text() == ""

    def test_the_configured_name_is_never_opened_again(self, sdk, wall, tmp_path):
        # First run after the change: a file every earlier session opened,
        # with no record of it anywhere.
        sdk.disk.open("alhazen.EDF")
        sdk.disk.write("alhazen.EDF", b"BEFORE THE CHANGE")
        for n in range(2):
            session(sdk, wall, tmp_path, tmp_path / f"run{n}" / "run.edf")
        tracker_on(sdk, tmp_path, for_check=True).connect()
        assert sdk.disk.holds("ALHAZEN.edf") == b"BEFORE THE CHANGE"
        assert sdk.disk.replaced == []

    def test_no_free_name_is_a_named_setup_error_and_opens_nothing(
        self, sdk, wall, tmp_path, monkeypatch
    ):
        monkeypatch.setattr(host_files, "MAX_NAME_TRIES", 2)
        folder = tmp_path / "eyelink" / host_files.RECORDS_DIR
        folder.mkdir(parents=True)
        seconds = int(wall.now) - host_files.NAME_EPOCH_S
        for step in range(2):
            (folder / f"{host_files.session_name('alhazen.EDF', seconds + step)}.json").touch()
        with pytest.raises(EyeLinkDataFileError, match="no name for this session's EDF"):
            tracker_on(sdk, tmp_path).connect()
        assert sdk.disk.opened == []
        assert sdk.hosts[-1].closed

    def test_a_record_that_cannot_be_written_refuses_the_session(self, sdk, tmp_path):
        (tmp_path / "eyelink").write_text("a file where the folder should be")
        with pytest.raises(EyeLinkDataFileError, match="cannot write the record"):
            tracker_on(sdk, tmp_path).connect()
        assert sdk.disk.opened == []


class TestASuccessfulTransferClearsOnlyItsOwnRecord:
    def test_the_others_stay(self, sdk, wall, tmp_path):
        lost, _ = session(sdk, wall, tmp_path, tmp_path / "run1" / "run.edf", transfer="cancelled")
        marker = legacy_marker(tmp_path, tmp_path / "old" / "run.edf")
        kept = marker.read_bytes()
        good, error = session(sdk, wall, tmp_path, tmp_path / "run2" / "run.edf")
        assert error is None
        assert list(records(tmp_path)) == [lost.host_file]
        assert marker.read_bytes() == kept
        assert good.host_file not in records(tmp_path)

    def test_a_failed_connect_leaves_no_record_of_its_own(self, sdk, wall, tmp_path, monkeypatch):
        lost, _ = session(sdk, wall, tmp_path, tmp_path / "run1" / "run.edf", transfer="cancelled")
        make = sdk.module.EyeLink

        def refusing(host_ip):
            host = make(host_ip)
            host.open_error = -1
            return host

        monkeypatch.setattr(sdk.module, "EyeLink", refusing)
        with pytest.raises(EyeLinkDataFileError, match="did not open data file"):
            tracker_on(sdk, tmp_path).connect()
        assert list(records(tmp_path)) == [lost.host_file]

    def test_no_recording_asked_for_leaves_none(self, sdk, wall, tmp_path):
        tracker = tracker_on(sdk, tmp_path)
        tracker.connect()
        assert list(records(tmp_path)) == [tracker.host_file]
        tracker.shutdown(None)
        assert records(tmp_path) == {}

    def test_a_copy_made_by_hand_clears_that_record_alone(self, sdk, wall, tmp_path, caplog):
        a, _ = session(sdk, wall, tmp_path, tmp_path / "run1" / "run.edf", transfer="cancelled")
        b, _ = session(sdk, wall, tmp_path, tmp_path / "run2" / "run.edf", transfer="cancelled")
        (tmp_path / "run1" / "run.edf").write_bytes(b"EDF copied by hand")
        caplog.clear()
        with caplog.at_level(logging.WARNING):
            later = tracker_on(sdk, tmp_path)
            later.connect()
        assert [f.name for f in later.unrecovered_host_files] == [b.host_file]
        assert f"'{a.host_file}'" not in caplog.text
        assert sorted(records(tmp_path)) == sorted([b.host_file, later.host_file])

    def test_what_a_failed_transfer_left_is_not_a_recovery(self, sdk, wall, tmp_path):
        # Half the file arrived. It is at the destination and not empty, and
        # is still not the recording.
        lost, error = session(
            sdk, wall, tmp_path, tmp_path / "run1" / "run.edf", transfer="partial", edf=b"12345678"
        )
        assert "a partial copy" in str(error)
        later = tracker_on(sdk, tmp_path)
        later.connect()
        assert [f.name for f in later.unrecovered_host_files] == [lost.host_file]
        later.shutdown(None)
        (tmp_path / "run1" / "run.edf").write_bytes(b"12345678")  # the whole file, by hand
        wall.now += 60
        after = tracker_on(sdk, tmp_path)
        after.connect()
        assert after.unrecovered_host_files == []


class TestLegacyMarkers:
    def test_a_review_2_3_marker_warns_instead_of_refusing_and_is_kept(
        self, sdk, wall, tmp_path, caplog
    ):
        sdk.disk.open("alhazen.EDF")
        sdk.disk.write("alhazen.EDF", b"LEGACY RECORDING")
        belongs = tmp_path / "old" / "run.edf"
        marker = legacy_marker(tmp_path, belongs)
        kept = marker.read_bytes()
        with caplog.at_level(logging.WARNING):
            tracker, error = session(sdk, wall, tmp_path, tmp_path / "run2" / "run.edf")
        assert error is None
        assert "'alhazen.EDF'" in caplog.text and str(belongs) in caplog.text
        (pending,) = tracker.unrecovered_host_files
        assert pending.legacy and pending.name == "alhazen.EDF" and pending.record == marker
        assert marker.read_bytes() == kept
        assert sdk.disk.holds("alhazen.EDF") == b"LEGACY RECORDING"
        assert sdk.disk.replaced == []
        assert "alhazen.EDF" not in sdk.disk.received

    def test_an_open_marker_has_no_destination_and_says_so(self, sdk, wall, tmp_path, caplog):
        marker = legacy_marker(
            tmp_path, None, state="open", why="a session opened it and has not closed it"
        )
        with caplog.at_level(logging.WARNING):
            tracker_on(sdk, tmp_path).connect()
        assert "'alhazen.EDF'" in caplog.text
        assert "Where it belongs is not recorded" in caplog.text
        assert str(marker) in caplog.text
        assert marker.exists()

    def test_a_marker_for_another_configured_name_is_found_too(self, sdk, wall, tmp_path, caplog):
        other = EyeTrackerConfig(backend="eyelink", edf_host_filename="amodal.EDF")
        marker = host_file_marker(tmp_path, other)
        marker.parent.mkdir(parents=True)
        marker.write_text(json.dumps({"host_file": "amodal.EDF", "state": "not retrieved"}))
        with caplog.at_level(logging.WARNING):
            tracker_on(sdk, tmp_path).connect()
        assert "'amodal.EDF'" in caplog.text
        assert marker.exists()

    def test_copying_the_file_to_its_run_still_clears_it(self, sdk, wall, tmp_path):
        belongs = tmp_path / "old" / "run.edf"
        marker = legacy_marker(tmp_path, belongs)
        belongs.parent.mkdir()
        belongs.write_bytes(b"EDF copied by hand")
        tracker = tracker_on(sdk, tmp_path)
        tracker.connect()
        assert tracker.unrecovered_host_files == []
        assert not marker.exists()

    def test_an_empty_file_at_the_destination_keeps_the_marker_and_warns(
        self, sdk, wall, tmp_path, caplog
    ):
        belongs = tmp_path / "old" / "run.edf"
        marker = legacy_marker(tmp_path, belongs)
        belongs.parent.mkdir()
        belongs.touch()
        with caplog.at_level(logging.WARNING):
            tracker = tracker_on(sdk, tmp_path)
            tracker.connect()
        assert [f.name for f in tracker.unrecovered_host_files] == ["alhazen.EDF"]
        assert marker.exists()
        assert f"not taken for the recording: {belongs} is empty" in caplog.text

    def test_the_half_file_a_2_3_transfer_left_does_not_clear_it(self, sdk, wall, tmp_path, caplog):
        belongs = tmp_path / "old" / "run.edf"
        marker = legacy_marker(
            tmp_path,
            belongs,
            why=f"{belongs} holds 4 bytes where the Host PC sent 8: a partial copy",
        )
        belongs.parent.mkdir()
        belongs.write_bytes(b"1234")
        tracker = tracker_on(sdk, tmp_path)
        tracker.connect()
        assert [f.name for f in tracker.unrecovered_host_files] == ["alhazen.EDF"]
        assert marker.exists()
        assert "holds 4 bytes where the Host PC sent 8" in caplog.text

    def test_the_error_2_3_raised_is_still_importable(self):
        assert issubclass(HostFileNotRecovered, EyeLinkDataFileError)


class TestCheckRig:
    def rig(self, tmp_path) -> RigConfig:
        return RigConfig(
            monitor=MONITOR,
            display=DisplayConfig(backend="simulated"),
            devices=DevicesConfig(eyetracker=CFG),
            data_root=tmp_path / "data",
        )

    def check(self, tmp_path, monkeypatch):
        clock = FakeClock(start=100.0)
        sdk = install_fake_pylink(monkeypatch, clock)
        return sdk, clock

    def test_it_writes_nothing_under_the_data_root(self, tmp_path, monkeypatch, wall):
        sdk, clock = self.check(tmp_path, monkeypatch)
        result = checks._check_eyetracker(self.rig(tmp_path), clock=clock, sleep=clock.advance)
        assert result.ok, result.detail
        assert not (tmp_path / "data").exists()
        assert result.evidence["edf_host_file"] == "ALCHK.EDF"
        assert result.evidence["edf_unrecovered"] == []

    def test_it_opens_only_the_name_kept_for_checks(self, tmp_path, monkeypatch, wall):
        sdk, clock = self.check(tmp_path, monkeypatch)
        data_root = tmp_path / "data"
        sdk.disk.open("alhazen.EDF")
        sdk.disk.write("alhazen.EDF", b"BEFORE THE CHANGE")
        lost, _ = session(
            sdk, wall, data_root, tmp_path / "run1" / "run.edf", transfer="cancelled", edf=b"LOST"
        )
        marker = legacy_marker(data_root, None)
        before = {p: p.read_bytes() for p in data_root.rglob("*") if p.is_file()}
        opened = len(sdk.disk.opened)
        for _ in range(2):
            result = checks._check_eyetracker(self.rig(tmp_path), clock=clock, sleep=clock.advance)
            assert result.ok, result.detail
        # Twice the same name, which is its own to replace; nothing else.
        assert sdk.disk.opened[opened:] == ["ALCHK.EDF", "ALCHK.EDF"]
        assert sdk.disk.replaced == ["ALCHK.EDF"]
        assert sdk.disk.holds(lost.host_file) == b"LOST"
        assert sdk.disk.holds("alhazen.EDF") == b"BEFORE THE CHANGE"
        assert set(sdk.disk.received) == {lost.host_file}
        # No record made, changed or removed.
        assert {p: p.read_bytes() for p in data_root.rglob("*") if p.is_file()} == before
        assert marker.exists()
        assert [f["host_file"] for f in result.evidence["edf_unrecovered"]] == sorted(
            ["alhazen.EDF", lost.host_file], key=lambda n: n != "alhazen.EDF"
        )

    def test_a_recovery_made_by_hand_is_not_cleared_by_a_check(self, tmp_path, monkeypatch, wall):
        sdk, clock = self.check(tmp_path, monkeypatch)
        data_root = tmp_path / "data"
        session(sdk, wall, data_root, tmp_path / "run1" / "run.edf", transfer="cancelled")
        (tmp_path / "run1" / "run.edf").write_bytes(b"EDF copied by hand")
        before = sorted(data_root.rglob("*"))
        checks._check_eyetracker(self.rig(tmp_path), clock=clock, sleep=clock.advance)
        assert sorted(data_root.rglob("*")) == before

    def test_a_check_name_still_on_the_host_as_a_recording_is_not_opened(
        self, tmp_path, monkeypatch, wall, caplog
    ):
        sdk, clock = self.check(tmp_path, monkeypatch)
        legacy_marker(tmp_path / "data", None, host_file="alchk.edf")
        result = checks._check_eyetracker(self.rig(tmp_path), clock=clock, sleep=clock.advance)
        assert result.ok, result.detail
        assert result.evidence["edf_host_file"] == "ALCHK0.EDF"
