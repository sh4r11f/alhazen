"""pypixxlib in the environments alhazen builds and the errors that say it is missing.

pypixxlib is not on PyPI, so no uv.lock names it: ``uv sync --locked`` builds an
environment without it and removes it from one that had it. On a VPixx rig the
Measure rig's Reward connection then said only "docs/eye-tracker.md says how".
"""

from __future__ import annotations

import os
import stat
import sys
from pathlib import Path

import pytest

from alhazen.cli import workspace_library
from alhazen.cli.workspace_library import default_sync, install_vpixx_sdk
from alhazen.config.models import SyncHwConfig
from alhazen.devices.sync import DatapixxSync
from alhazen.devices.vpixx import pypixxlib_missing_message
from alhazen.errors import SyncError


def fake_uv(tmp_path: Path, exit_code: int = 0) -> tuple[str, Path]:
    """A stand-in uv that records its arguments, one call per line, and exits."""
    calls = tmp_path / "uv-calls.txt"
    script = tmp_path / "uv"
    script.write_text(
        f"#!{sys.executable}\n"
        "import sys\n"
        f"open({str(calls)!r}, 'a').write(' '.join(sys.argv[1:]) + '\\n')\n"
        f"sys.exit({exit_code})\n"
    )
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return str(script), calls


@pytest.fixture
def software_tools(tmp_path):
    directory = tmp_path / "Software Tools" / "pypixxlib"
    directory.mkdir(parents=True)
    archive = directory / "pypixxlib-1.9.2.tar.gz"
    archive.write_bytes(b"")
    return directory, archive


posix_only = pytest.mark.skipif(os.name == "nt", reason="the fake uv is a POSIX script")


class TestMessages:
    def test_datapixx_sync_lines_name_the_install_commands(self, monkeypatch):
        monkeypatch.setitem(sys.modules, "pypixxlib", None)
        cfg = SyncHwConfig(backend="datapixx", event_lines={"STIM_ON": "DATAPIXX3/dout17"})
        with pytest.raises(SyncError) as excinfo:
            DatapixxSync(cfg)
        message = str(excinfo.value)
        assert f"this runs in ({sys.executable})" in message
        assert "uv pip install --python" in message
        assert "uv sync --inexact" in message
        assert "sync backend 'simulated'" in message

    def test_the_shared_message_names_the_archive_found(self, software_tools):
        directory, archive = software_tools
        message = pypixxlib_missing_message(directory)
        assert f'uv pip install --python "{sys.executable}" "{archive}"' in message
        assert "docs/" not in message


@posix_only
class TestCopyEnvironment:
    def test_the_sdk_goes_into_the_copy_environment(self, tmp_path, software_tools):
        directory, archive = software_tools
        uv, calls = fake_uv(tmp_path)
        log = tmp_path / "log" / "build.log"
        log.parent.mkdir()
        venv = tmp_path / "copy" / ".venv"
        assert install_vpixx_sdk(uv, venv, dict(os.environ), log, directory) is True
        assert calls.read_text().splitlines() == [f"pip install --python {venv} {archive}"]
        assert "VPixx SDK, not on PyPI" in log.read_text()

    def test_no_software_tools_means_no_install(self, tmp_path):
        uv, calls = fake_uv(tmp_path)
        log = tmp_path / "build.log"
        absent = tmp_path / "no-software-tools"
        assert install_vpixx_sdk(uv, tmp_path / ".venv", {}, log, absent) is False
        assert not calls.exists()

    def test_a_failed_install_is_logged_not_raised(self, tmp_path, software_tools):
        directory, _ = software_tools
        uv, _ = fake_uv(tmp_path, exit_code=2)
        log = tmp_path / "build.log"
        assert install_vpixx_sdk(uv, tmp_path / ".venv", dict(os.environ), log, directory) is False
        assert "pypixxlib was not installed (uv exited 2)" in log.read_text()

    def test_a_download_syncs_then_installs_the_sdk(self, tmp_path, software_tools, monkeypatch):
        # The bug: the dashboard built every copy with `uv sync --locked` alone,
        # so on a VPixx rig each downloaded experiment lacked pypixxlib.
        directory, archive = software_tools
        uv, calls = fake_uv(tmp_path)
        monkeypatch.setattr(workspace_library, "find_uv", lambda: uv)
        monkeypatch.setattr(workspace_library, "VPIXX_ARCHIVE_DIR", directory)
        root = tmp_path / "copy"
        root.mkdir()
        default_sync(root, ["psychopy"], tmp_path / "logs" / "build.log")
        assert calls.read_text().splitlines() == [
            "sync --locked --extra psychopy",
            f"pip install --python {root / '.venv'} {archive}",
        ]
