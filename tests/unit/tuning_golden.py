"""A golden entry for the tests of ``alhazen.agent.tuning``: an experiment invented here.

"Dot side": a fixation point, then a dot left or right of it until a key is pressed. The
methods text below is what a paper would say; ``TASK`` is the reference implementation,
on the starter ``alhazen new`` writes. ``FAULTS`` are the four planted errors every entry
is meant to have, each an exact edit. ``write_entry`` puts the entry in a folder, as one
is kept on disk.
"""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Any

from tests.unit.agent_support import _Response
from tests.unit.test_agent_tuning_compare import experiment

from alhazen.agent import drafts
from alhazen.agent.tuning import rubric
from alhazen.agent.tuning.evidence import answer_table
from alhazen.agent.tuning.golden import files_sha256

TITLE = "Dot side"
TASK_PATH = "src/dot_side/task.py"

METHODS = """Each trial began with a white fixation point at the centre of the screen for
500 ms. A white dot then appeared 4 degrees to the left or to the right of the centre, and
stayed until the participant pressed a key: F for a dot on the left, J for a dot on the
right. The screen was then blank for 200 ms before the next trial. A session had 8 trials,
4 with the dot on each side, in random order. No feedback was given.
"""

TASK_YAML = """fixation: {ms: 500}
response_timeout: {ms: 30000}
gap: {ms: 200}
iti: {ms: 50}
paradigm:
  kind: sequence
  n_per_condition: 4
  shuffle: true
"""

ASSUMED = (
    "# ASSUMED: the methods do not give the dot's diameter; 0.5 degrees is this code's choice.\n"
)

TASK = f'''"""Dot side: a fixation point, then a dot on the left or the right, answered F or J."""

from __future__ import annotations

from pathlib import Path

import numpy as np

from alhazen import Condition, Duration, Model, Task, TrialPlan, TrialSetup, outcomes
from alhazen.core.events import EventSchema
from alhazen.devices.response import ResponseSample
from alhazen.paradigms.config import SchedulerConfig
from alhazen.stimuli.fixation import make_fixation
from alhazen.task import phases

SIDES = ("left", "right")
KEY_FOR_SIDE = {{"left": "f", "right": "j"}}
ECCENTRICITY_DVA = 4.0
FIXATION_DVA = 0.3
{ASSUMED}DOT_DVA = 0.5
ANSWER_ON_POLL = 2


class DotSideTaskParams(Model):
    fixation: Duration = Duration(ms=500)
    response_timeout: Duration = Duration(ms=30000)
    gap: Duration = Duration(ms=200)
    iti: Duration = Duration(ms=50)
    paradigm: SchedulerConfig = SchedulerConfig(n_per_condition=4)


class ScriptedObserver:
    """A simulated participant who answers every trial by ``KEY_FOR_SIDE``."""

    def __init__(self) -> None:
        self._side: str | None = None
        self._polls_left: int | None = None

    def on_event(self, event) -> None:
        if event.name == "TRIAL_START":
            self._side = str(event.payload["side"])
            self._polls_left = None
        elif event.name == "RESPONSE_CUE" and self._side is not None:
            self._polls_left = ANSWER_ON_POLL

    def poll(self) -> ResponseSample:
        if self._polls_left is None or self._side is None:
            return ResponseSample()
        self._polls_left -= 1
        if self._polls_left > 0:
            return ResponseSample()
        self._polls_left = None
        return ResponseSample(keys=(KEY_FOR_SIDE[self._side],))


class DotSideTask(Task):
    name = "dot-side"
    events = EventSchema(("FIXATION_ON", "RESPONSE_CUE", "RESPONSE"))
    outcomes = outcomes(
        CORRECT=dict(completed=True, success=True),
        WRONG=dict(completed=True, success=False),
        NO_RESPONSE=dict(completed=False),
    )
    params_model = DotSideTaskParams

    @classmethod
    def default_params(cls) -> Path:
        return Path(__file__).resolve().parents[2] / "configs" / "task.yaml"

    def instructions(self) -> str | None:
        return "Press F for a dot on the left and J for a dot on the right."

    def conditions(self, rng: np.random.Generator) -> list[Condition]:
        return [Condition({{"side": side}}) for side in SIDES]

    def build_trial(self, setup: TrialSetup) -> TrialPlan:
        params: DotSideTaskParams = self.params  # type: ignore[assignment]
        hz = setup.refresh_rate_hz
        side = str(setup.condition.params["side"])
        x = setup.screen.deg2px(ECCENTRICITY_DVA) * (-1 if side == "left" else 1)
        keys = {{
            key: self.outcomes["CORRECT" if key == KEY_FOR_SIDE[side] else "WRONG"]
            for key in KEY_FOR_SIDE.values()
        }}
        return TrialPlan(
            phases=[
                phases.Feedback(
                    ["fixation"], params.fixation.seconds(hz), onset_event="FIXATION_ON"
                ),
                phases.ResponseWindow(
                    keys=keys,
                    timeout_s=params.response_timeout.seconds(hz),
                    on_timeout=self.outcomes["NO_RESPONSE"],
                    stimulus_keys=["dot"],
                ),
                phases.Blank(duration_s=params.gap.seconds(hz)),
            ],
            stimuli={{
                "fixation": make_fixation(setup.display, setup.screen, FIXATION_DVA),
                "dot": make_fixation(setup.display, setup.screen, DOT_DVA, pos=(x, 0.0)),
            }},
            regions={{}},
            record={{"side": side}},
        )

    def simulation(self, seed: int):
        from alhazen.modes.simulation import Simulation

        return Simulation(response=ScriptedObserver(), describe={{"observer": "scripted"}})
'''

TEST_TASK = """from dot_side.task import ECCENTRICITY_DVA, KEY_FOR_SIDE, SIDES, DotSideTaskParams


def test_the_stated_sides_keys_and_times():
    assert SIDES == ("left", "right")
    assert KEY_FOR_SIDE == {"left": "f", "right": "j"}
    assert ECCENTRICITY_DVA == 4.0
    params = DotSideTaskParams()
    assert (params.fixation.ms, params.gap.ms) == (500, 200)
    assert params.paradigm.n_per_condition == 4
"""

README_ASSUMED = "\n## Assumptions\n\nThe dot's diameter is not in the methods: 0.5 degrees.\n"

README = f"# {TITLE}\n\nThe dot side task of the methods text.\n{README_ASSUMED}"

# name, the rubric item that must drop, and the edits: (path, find, replace).
FAULTS: list[dict[str, Any]] = [
    {
        "name": "fixation-one-frame-long",
        "item": "timing",
        "edits": [
            {
                "path": "configs/task.yaml",
                "find": "fixation: {ms: 500}",
                "replace": "fixation: {frames: 31}",
            }
        ],
    },
    {
        "name": "three-left-for-one-right",
        "item": "design",
        "edits": [
            {
                "path": TASK_PATH,
                "find": "for side in SIDES]",
                "replace": 'for side in ("left", "left", "left", "right")]',
            }
        ],
    },
    {
        "name": "keys-swapped",
        "item": "responses",
        "edits": [
            {
                "path": TASK_PATH,
                "find": 'KEY_FOR_SIDE = {"left": "f", "right": "j"}',
                "replace": 'KEY_FOR_SIDE = {"left": "j", "right": "f"}',
            }
        ],
    },
    {
        "name": "dot-size-not-declared",
        "item": "unstated",
        "edits": [
            {"path": TASK_PATH, "find": ASSUMED, "replace": ""},
            {"path": "README.md", "find": README_ASSUMED, "replace": ""},
        ],
    },
]


def reference_files() -> dict[str, bytes]:
    files = {path: text.encode() for path, text in drafts.starter(TITLE).files.items()}
    files.update(
        {
            TASK_PATH: TASK.encode(),
            "configs/task.yaml": TASK_YAML.encode(),
            "tests/test_task.py": TEST_TASK.encode(),
            "README.md": README.encode(),
        }
    )
    return files


def entry(files: dict[str, bytes] | None = None, **changes: Any) -> dict[str, Any]:
    """``golden.json`` for the reference (or ``files``), with ``changes`` on top."""
    data: dict[str, Any] = {
        "version": 1,
        "title": TITLE,
        "methods": "methods.txt",
        "reference": {
            "folder": "reference",
            "commit": "0123456789abcdef0123456789abcdef01234567",
            "sha256": files_sha256(files if files is not None else reference_files()),
        },
        "deviations": [
            {
                "id": "response-timeout",
                "text": "The methods give no limit on the response; the reference ends a "
                "trial without a key after 30 s.",
                "value": "30000 ms",
            }
        ],
        "unstated": [
            {"id": "dot-diameter", "text": "The diameter of the dot.", "value": "0.5 degrees"}
        ],
        "expected": [
            {
                "item": "timing",
                "level": "full",
                "deviations": ["response-timeout"],
                "audit": "Every simulated trial is answered long before the limit, so no "
                "stated time is changed by it.",
            }
        ],
        "faults": FAULTS,
    }
    data.update(changes)
    return data


# A second entry: the same paper, with a reference that knowingly shows the fixation point
# one frame longer than the methods say. ``reference_files()`` is then the paper-faithful
# candidate.
LONG_FIXATION = ("fixation: {ms: 500}", "fixation: {frames: 31}")
DEVIATING: dict[str, Any] = {
    "deviations": [
        {
            "id": "fixation-31-frames",
            "text": "The methods say 500 ms (30 frames at 60 Hz); the reference shows the "
            "fixation point for 31 frames.",
            "value": "31 frames",
        }
    ],
    "expected": [
        {
            "item": "timing",
            "level": "partial",
            "deviations": ["fixation-31-frames"],
            "audit": "Checked by hand against the methods: one stated duration is one "
            "frame long, every other duration is as stated.",
        }
    ],
    "faults": [
        {
            "name": "fixation-ten-frames-long",
            "item": "timing",
            "edits": [
                {
                    "path": "configs/task.yaml",
                    "find": "fixation: {frames: 31}",
                    "replace": "fixation: {frames: 40}",
                }
            ],
        },
        *FAULTS[1:],
    ],
}


def deviating_files() -> dict[str, bytes]:
    files = reference_files()
    files["configs/task.yaml"] = TASK_YAML.replace(*LONG_FIXATION).encode()
    return files


def write_deviating_entry(folder: Path, **changes: Any) -> Path:
    return write_entry(folder, files=deviating_files(), **{**DEVIATING, **changes})


def write_entry(folder: Path, files: dict[str, bytes] | None = None, **changes: Any) -> Path:
    """The entry on disk, in ``folder``; returns ``folder``."""
    files = files if files is not None else reference_files()
    for path, body in files.items():
        target = folder / "reference" / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(body)
    (folder / "methods.txt").write_text(METHODS, encoding="utf-8")
    (folder / "golden.json").write_text(json.dumps(entry(files, **changes)), encoding="utf-8")
    return folder


OPENAI_URL = "https://api.openai.com/v1/chat/completions"
ASKED = tuple(item.id for item in rubric.ITEMS if item.decided_by == "reviewer")


def asked_in(text: str) -> tuple[str, ...]:
    """The items a request asks for, from its last line."""
    return tuple(text.rsplit("Answer now with the JSON object for: ", 1)[1].split(", "))


def answer_for(text: str, **levels: Any) -> dict[str, Any]:
    """``answer`` for the items the request ``text`` asks for."""
    return answer(asked_in(text), **levels)


def answer(asked: tuple[str, ...] = ASKED, **levels: Any) -> dict[str, Any]:
    """A reviewer's answer for the items ``asked``: full marks, except the items named. An
    item is given as a level, cited from the methods, or as (level, findings)."""
    items = []
    for item_id in asked:
        given = levels.get(item_id, "full")
        level, findings = given if isinstance(given, tuple) else (given, None)
        if findings is None:
            findings = (
                []
                if level == "full"
                else [{"text": "It differs.", "cites": [{"methods": "pressed a key: F for a dot"}]}]
            )
        items.append({"id": item_id, "level": level, "findings": findings})
    return {"items": items}


class ScriptedReviewer:
    """A urlopen stand-in for the OpenAI chat API: ``decide(request text, turn)`` gives
    each answer, as an object to encode or as text; ``turn`` is 1 for a first request and
    2 for the one asked again. Every request is kept. Nothing reaches a network."""

    def __init__(self, decide: Any = None) -> None:
        self.decide = decide or (lambda text, turn: answer_for(text))
        self.requests: list[dict[str, Any]] = []
        self.headers: list[dict[str, str]] = []
        self.urls: list[str] = []

    def __call__(self, request: Any, timeout: float) -> Any:
        body = json.loads(request.data)
        self.requests.append(body)
        self.headers.append({k.lower(): v for k, v in request.header_items()})
        self.urls.append(request.full_url)
        users = [m for m in body["messages"] if m["role"] == "user"]
        said = self.decide(text_of(users[0]), len(users))
        return _Response(
            {
                "model": body["model"],
                "choices": [
                    {
                        "message": {"content": said if isinstance(said, str) else json.dumps(said)},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 1000, "completion_tokens": 50},
            }
        )


def text_of(message: dict[str, Any]) -> str:
    content = message["content"]
    if isinstance(content, str):
        return content
    return "".join(part.get("text", "") for part in content if part.get("type") == "text")


def images_of(message: dict[str, Any]) -> int:
    content = message["content"]
    return 0 if isinstance(content, str) else sum(p.get("type") == "image_url" for p in content)


# ------------------------------------------------------------------ hand-written evidence
def record(**changes: Any) -> dict[str, Any]:
    """A record of sessions that were run: ``experiment`` with the sandbox named."""
    evidence = experiment(**changes)
    evidence.isolation = "bubblewrap"
    for session in evidence.sessions:
        session["answers"] = answer_table(session["runs"]["still"])
    return evidence.as_dict()


def with_pictures(evidence: dict[str, Any], folder: Path, shade: int) -> dict[str, Any]:
    """``evidence`` with an image for every picture of its rendered trials, in ``folder``."""
    from PIL import Image

    out = copy.deepcopy(evidence)
    folder.mkdir(parents=True, exist_ok=True)
    for trial in out["sessions"][0]["rendered"]["trials"]:
        for index, picture in enumerate(trial["pictures"]):
            name = f"trial-{trial['n']:04d}-picture-{index:05d}.png"
            Image.new("RGB", (32, 24), (shade, 40 * index, 40 * trial["n"])).save(folder / name)
            picture.update(image=name, hash=f"{shade}-{trial['n']}-{index}")
    return out


def blocks(text: str) -> dict[str, list[str]]:
    """The data blocks of a request, by name, each as its lines without their numbers.
    Fails when a line inside a block does not carry its number."""
    found: dict[str, list[str]] = {}
    name = None
    for line in text.split("\n"):
        if name is None:
            opened = re.fullmatch(r"<<<data (\".*\")>>>", line)
            if opened:
                name = json.loads(opened.group(1))
                found[name] = []
        elif line == "<<<end>>>":
            name = None
        else:
            numbered = re.fullmatch(r"(\d+)\| (.*)", line)
            assert numbered and int(numbered.group(1)) == len(found[name]) + 1, line
            found[name].append(numbered.group(2))
    assert name is None
    # What is given once for both: as each side's, the way a reader takes it.
    for path in found.get("candidate files the same as the reference's", []):
        found[f"candidate file {path}"] = found[f"reference file {path}"]
    for side in ("reference", "candidate"):
        if "evidence both" in found:
            found[f"evidence {side}"] = found["evidence both"] + [
                line for line in found[f"evidence {side}"] if line != "(nothing more)"
            ]
    return found
