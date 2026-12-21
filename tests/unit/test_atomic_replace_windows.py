"""Atomic replacement on Windows: a reader holding the target open.

A dashboard polls a measurement's status file while the measurement rewrites
it. On Windows the rename fails with WinError 5 for the moment the reader has
the file open; the writer retries, and a status write that still fails does
not end the measurement.
"""

from __future__ import annotations

import json
import os

import pytest

from alhazen.data import atomic
from alhazen.modes import measure_jobs
from alhazen.modes.measure_jobs import StatusFile


def _flaky_replace(fails: int):
    real = os.replace
    calls = {"n": 0}

    def replace(src, dst):
        calls["n"] += 1
        if calls["n"] <= fails:
            raise PermissionError(13, "Access is denied")
        real(src, dst)

    return replace, calls


class TestReplaceWhileAReaderHoldsTheFile:
    def test_windows_retries_until_the_reader_lets_go(self, tmp_path, monkeypatch):
        target = tmp_path / "measure-status.json"
        target.write_text("old", encoding="utf-8")
        replace, calls = _flaky_replace(3)
        monkeypatch.setattr(atomic.os, "replace", replace)
        monkeypatch.setattr(atomic.sys, "platform", "win32")
        monkeypatch.setattr(atomic.time, "sleep", lambda s: None)
        atomic.replace_atomically(target, "new")
        assert target.read_text(encoding="utf-8") == "new"
        assert calls["n"] == 4
        assert not (tmp_path / "measure-status.json.tmp").exists()

    def test_windows_gives_up_after_the_retries(self, tmp_path, monkeypatch):
        target = tmp_path / "measure-status.json"
        target.write_text("old", encoding="utf-8")
        replace, calls = _flaky_replace(10_000)
        monkeypatch.setattr(atomic.os, "replace", replace)
        monkeypatch.setattr(atomic.sys, "platform", "win32")
        monkeypatch.setattr(atomic.time, "sleep", lambda s: None)
        with pytest.raises(PermissionError) as refused:
            atomic.replace_atomically(target, "new")
        # What a person can act on, not "[WinError 5] Access is denied: 'x.tmp' -> 'x'".
        assert str(refused.value) == (
            f"{target} could not be replaced: another program has it open. "
            "Close it there and try again; nothing was changed."
        )
        assert ".tmp" not in str(refused.value)
        assert calls["n"] == atomic._REPLACE_ATTEMPTS
        assert target.read_text(encoding="utf-8") == "old"
        assert not (tmp_path / "measure-status.json.tmp").exists()

    def test_a_folder_in_the_files_place_is_refused_at_once_as_the_system_says_it(
        self, tmp_path, monkeypatch
    ):
        target = tmp_path / "trials.csv"
        target.mkdir()
        replace, calls = _flaky_replace(10_000)
        monkeypatch.setattr(atomic.os, "replace", replace)
        monkeypatch.setattr(atomic.sys, "platform", "win32")
        monkeypatch.setattr(atomic.time, "sleep", lambda s: None)
        with pytest.raises(PermissionError) as refused:
            atomic.replace_atomically(target, "new")
        assert "another program" not in str(refused.value)
        assert calls["n"] == 1

    def test_other_platforms_do_not_retry(self, tmp_path, monkeypatch):
        target = tmp_path / "f.json"
        replace, calls = _flaky_replace(1)
        monkeypatch.setattr(atomic.os, "replace", replace)
        monkeypatch.setattr(atomic.sys, "platform", "linux")
        with pytest.raises(PermissionError):
            atomic.replace_atomically(target, "new")
        assert calls["n"] == 1


class TestStatusFileNeverEndsAMeasurement:
    def test_a_failed_status_write_is_logged_not_raised(self, tmp_path, monkeypatch, caplog):
        def refuse(path, text, **kw):
            raise PermissionError(13, "Access is denied")

        monkeypatch.setattr(measure_jobs, "replace_atomically", refuse)
        status = StatusFile(tmp_path / "measure-status.json")
        fake = type("R", (), {"records": [], "stopped": False, "report_path": None})()
        with caplog.at_level("WARNING"):
            status.write(fake, None)
        assert "could not update the measurement status file" in caplog.text

    def test_the_status_file_is_still_written_normally(self, tmp_path):
        path = tmp_path / "run" / "measure-status.json"
        fake = type("R", (), {"records": [], "stopped": False, "report_path": None})()
        StatusFile(path).write(fake, "reward.juice")
        assert json.loads(path.read_text(encoding="utf-8"))["current"] == "reward.juice"


class TestTheOwnerOnlyWritersRetryToo:
    """server.json, the upload servers and the library keep their own
    owner-only temporary file, and renamed it with a bare os.replace: a
    dashboard starting while anything read its server.json (a launcher
    waiting for the address, a second instance, a virus scanner) ended at
    once with "CANNOT OPEN DASHBOARD: [WinError 5] Access is denied"."""

    @pytest.mark.parametrize(
        "module, writer",
        [
            ("alhazen.cli.dashboard", "_write_owner_only"),
            ("alhazen.cli.upload_servers", "_write_private"),
            ("alhazen.platform_client.library", "_write_private"),
        ],
    )
    def test_a_held_target_is_waited_for(self, tmp_path, monkeypatch, module, writer):
        import importlib

        target = tmp_path / "server.json"
        target.write_text("old", encoding="utf-8")
        replace, calls = _flaky_replace(3)
        monkeypatch.setattr(atomic.os, "replace", replace)
        monkeypatch.setattr(atomic.sys, "platform", "win32")
        monkeypatch.setattr(atomic.time, "sleep", lambda s: None)
        getattr(importlib.import_module(module), writer)(target, "new")
        assert target.read_text(encoding="utf-8") == "new"
        assert calls["n"] == 4
        assert [p.name for p in tmp_path.iterdir()] == ["server.json"]
