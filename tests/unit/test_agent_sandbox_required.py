"""Where the sandbox is required, a test that needs it fails instead of being skipped.

The tests marked ``sandbox`` are the only guard that generated code cannot read the
caller's files. CI sets ALHAZEN_REQUIRE_SANDBOX in the job that installs bubblewrap, so a
missing or broken sandbox there is a failure and not a quiet skip (see conftest.py).
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SANDBOX_TEST = (
    "tests/unit/test_agent_session.py::test_the_same_session_passes_inside_the_host_s_sandbox"
)


def _run_without_a_sandbox(tmp_path: Path, required: str | None) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("COV_", "COVERAGE_"))}
    env.pop("ALHAZEN_REQUIRE_SANDBOX", None)
    if required is not None:
        env["ALHAZEN_REQUIRE_SANDBOX"] = required
    if sys.platform.startswith("linux"):
        # Nothing on the search path, so bubblewrap is not found. Other systems have no
        # sandbox to hide.
        empty = tmp_path / "no-programs"
        empty.mkdir(exist_ok=True)
        env["PATH"] = str(empty)
    return subprocess.run(
        [sys.executable, "-m", "pytest", SANDBOX_TEST, "--no-cov", "-p", "no:cacheprovider", "-rs"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=300,
    )


@pytest.mark.slow
def test_a_sandbox_test_is_skipped_on_a_host_without_the_sandbox(tmp_path):
    for required in (None, "", "0"):
        done = _run_without_a_sandbox(tmp_path, required)
        assert done.returncode == 0, done.stdout + done.stderr
        assert "1 skipped" in done.stdout
        assert "no process sandbox on this host" in done.stdout


@pytest.mark.slow
def test_a_sandbox_test_fails_without_the_sandbox_where_it_is_required(tmp_path):
    done = _run_without_a_sandbox(tmp_path, "1")
    assert done.returncode == 1, done.stdout + done.stderr
    assert "1 failed" in done.stdout or "1 error" in done.stdout
    assert "ALHAZEN_REQUIRE_SANDBOX is set, and the sandbox cannot be used" in done.stdout
    assert "skipped" not in done.stdout
