"""The dashboard driven end to end: a real server, a real browser, real files.

Opt-in. Nothing here is collected unless ``ALHAZEN_E2E=1``, so the normal
suite and CI never start a browser. See README.md beside this file.
"""

from __future__ import annotations

import os
import shutil
from collections.abc import Iterator
from pathlib import Path

import pytest

ON = os.environ.get("ALHAZEN_E2E") == "1"
if not ON:
    collect_ignore_glob = ["test_*.py"]
else:
    from dashboard_e2e import (
        ARTIFACTS,
        BROWSERS,
        Dashboard,
        Page,
        credit,
        ladder_experiment,
        scaffold,
        write_coverage,
    )


if ON:

    @pytest.fixture(scope="session")
    def home(tmp_path_factory: pytest.TempPathFactory) -> Path:
        """Where the experiments live: a folder with a space and a non-ASCII
        letter in its name, the kind of path a lab machine really has."""
        root = tmp_path_factory.mktemp("e2e") / "Test Exp\u00e9riences"
        root.mkdir()
        return root

    @pytest.fixture(scope="session")
    def experiment(home: Path) -> Path:
        return scaffold(home, "audit_scaffold")

    @pytest.fixture(scope="session")
    def ladder(home: Path) -> Path:
        return ladder_experiment(home)

    @pytest.fixture(scope="session")
    def examples(home: Path) -> Path:
        """The repository's examples/, copied beside the scaffold."""
        source = Path(__file__).resolve().parents[3] / "examples"
        target = home / "examples"
        shutil.copytree(source, target, ignore=shutil.ignore_patterns("__pycache__", "data*"))
        return target

    @pytest.fixture(scope="session")
    def playwright_driver() -> Iterator[object]:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as driver:
            yield driver

    @pytest.fixture(scope="session", params=BROWSERS)
    def browser(request: pytest.FixtureRequest, playwright_driver: object) -> Iterator[object]:
        launched = getattr(playwright_driver, request.param).launch()
        launched.engine = request.param
        yield launched
        launched.close()

    @pytest.fixture(scope="session")
    def dashboard(
        browser: object, tmp_path_factory: pytest.TempPathFactory, experiment: Path
    ) -> Iterator[Dashboard]:
        """One dashboard per browser, with the scaffold registered and a
        simulated rig config as this machine's default."""
        state = tmp_path_factory.mktemp("state") / "Espace de travail"
        dash = Dashboard(state)
        dash.start()
        dash.post("/api/manage/register", {"path": str(experiment), "python": ""})
        dash.add_rig("alhazen/mac", default=True)
        yield dash
        dash.stop()

    @pytest.fixture
    def page(
        request: pytest.FixtureRequest, browser: object, dashboard: Dashboard
    ) -> Iterator[Page]:
        opened = Page(browser, dashboard)
        yield opened
        failed = getattr(request.node, "failed", False)
        opened.close(ARTIFACTS / f"{request.node.name}-{browser.engine}" if failed else None)

    @pytest.fixture(autouse=True)
    def _credit(request: pytest.FixtureRequest) -> Iterator[None]:
        yield
        credit(f"{request.node.path.name}::{request.node.originalname}")

    def pytest_sessionfinish(session: pytest.Session) -> None:
        """What the run touched, beside what the page and the server have."""
        write_coverage(ARTIFACTS / "coverage.json")

    @pytest.hookimpl(hookwrapper=True)
    def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo) -> Iterator[None]:
        outcome = yield
        report = outcome.get_result()
        if report.when in ("setup", "call") and report.failed:
            item.failed = True
