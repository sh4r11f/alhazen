"""The Mode menu's entries that are not run.py's: Preview images, drawn by
alhazen from the stimuli an experiment declares, or by the experiment's own
preview.py; and a declaration that cannot be used, which says so."""

from __future__ import annotations

import shutil
from collections.abc import Iterator
from pathlib import Path

import pytest
from dashboard_e2e import Dashboard, Page, scaffold

STIMULI = """import numpy as np

from alhazen.stimuli import StimulusImage


def stimulus_images(screen):
    size = int(round(screen.size2px(2.0)))
    return [
        StimulusImage("square-grey", np.full((size, size), 0.5), "a grey square"),
        StimulusImage("square-white", np.ones((size, size)), "the same square, white"),
    ]
"""

OWN = """import argparse
from pathlib import Path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", required=True)
    parser.add_argument("--rig")
    parser.add_argument("--label", default="own")
    args = parser.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{args.label}.txt").write_text("drawn by the experiment's own preview", "utf-8")


if __name__ == "__main__":
    main()
"""


@pytest.fixture
def made(home: Path, dashboard: Dashboard) -> Iterator[Path]:
    folder = scaffold(home, "drawn_task")
    yield folder
    for project in dashboard.projects():
        if project["name"] == folder.name:
            dashboard.post("/api/projects/remove", {"id": project["id"]})
    shutil.rmtree(folder, ignore_errors=True)


def declare(folder: Path, target: str) -> None:
    file = folder / "pyproject.toml"
    text = file.read_text(encoding="utf-8")
    file.write_text(f'{text}\n[tool.alhazen]\nstimuli = "{target}"\n', encoding="utf-8")


def start(page: Page, dashboard: Dashboard, folder: Path, mode: str) -> tuple[str, list[str]]:
    """Register the folder and open Session setup on the mode."""
    pid = dashboard.post("/api/manage/register", {"path": str(folder), "python": ""})["id"]
    page.open(f"#/setup?project={pid}&mode={mode}")
    page.page.wait_for_selector("main [data-act=r4-start]")
    page.page.evaluate("document.querySelectorAll('main details').forEach(d => { d.open = true })")
    modes = page.page.evaluate(
        "[...document.querySelectorAll('main select[name=mode] option')]"
        ".map(o => o.value + '=' + o.textContent.trim())"
    )
    return pid, modes


def run(page: Page, dashboard: Dashboard) -> dict:
    before = {r["id"] for r in dashboard.runs()}
    page.page.locator("main [data-act=r4-start]").first.click()
    page.settle(1500)
    new = [r for r in dashboard.runs() if r["id"] not in before]
    assert new, page.text("main")[-800:]
    return dashboard.wait_run(new[0]["id"], 180)


def test_declared_stimuli_are_drawn_by_preview_images(
    page: Page, dashboard: Dashboard, made: Path
) -> None:
    (made / "src" / "drawn_task" / "stimulus_set.py").write_text(STIMULI, encoding="utf-8")
    declare(made, "drawn_task.stimulus_set:stimulus_images")
    pid, modes = start(page, dashboard, made, "alhazen.preview")
    assert "alhazen.preview=Preview images" in modes, modes
    # It takes no task and no seed.
    assert page.page.input_value("main select[name=mode]") == "alhazen.preview"
    shown = page.page.evaluate(
        "[...document.querySelectorAll('main [name]')].filter(e => e.offsetParent).map(e => e.name)"
    )
    assert "seed" not in shown and "params" not in shown, shown
    done = run(page, dashboard)
    assert done["status"] == "completed", done["log"][-1500:]
    assert done["command"][done["command"].index("-m") + 1 :][:2] == ["alhazen", "preview"]
    media = Path(done["directory"]) / "media"
    assert {p.name for p in media.iterdir()} == {
        "README.md",
        "square-grey.png",
        "square-white.png",
    }
    assert "a grey square" in (media / "README.md").read_text(encoding="utf-8")
    page.open(f"#/sessions/{done['id'][:8]}?project={pid}")
    page.wait_text("square-grey.png", "main")
    assert page.errors == [], page.errors


def test_an_experiments_own_preview_is_run_with_its_own_flags(
    page: Page, dashboard: Dashboard, made: Path
) -> None:
    (made / "src" / "drawn_task" / "preview.py").write_text(OWN, encoding="utf-8")
    pid, modes = start(page, dashboard, made, "drawn_task.preview")
    assert "drawn_task.preview=Preview images" in modes, modes
    assert not any(m.startswith("alhazen.preview=") for m in modes)
    box = page.page.locator("main [name=extra]").first
    box.fill("--label tel-été")
    box.dispatch_event("change")
    page.settle(200)
    done = run(page, dashboard)
    assert done["status"] == "completed", done["log"][-1500:]
    written = Path(done["directory"]) / "media" / "tel-été.txt"
    assert written.read_text(encoding="utf-8") == "drawn by the experiment's own preview"
    assert page.errors == [], page.errors


def test_a_declaration_that_cannot_be_used_keeps_the_key_and_says_why(
    page: Page, dashboard: Dashboard, made: Path
) -> None:
    declare(made, "no colon here")
    _, modes = start(page, dashboard, made, "alhazen.preview")
    assert "alhazen.preview=Preview images" in modes, modes
    before = {r["id"] for r in dashboard.runs()}
    page.page.locator("main [data-act=r4-start]").first.click()
    page.settle(1500)
    said = page.text("main")
    assert "stimuli" in said and "no colon here" in said, said[-800:]
    assert all(r["status"] != "completed" for r in dashboard.runs() if r["id"] not in before)
