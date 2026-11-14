"""Measure rig's prompts answered on the experiment dashboard instead of at the rig.

A measurement that needs a person (a beaker read, a tape measure, arming the
reward) asks through :class:`~alhazen.modes.measure_jobs.Operator`. By default
that is the rig's own window and keyboard (``WindowOperator``): the prompt is
drawn on the presentation monitor and typed there. That is the right place
when the person is at the rig, and an awkward one when the presentation
monitor faces a chair, sits in a booth, or is not where the experimenter is.

:class:`AnswerFileOperator` asks through the dashboard instead
(``--measure-answers PATH``):

- each prompt is published in the run's status file (``StatusFile.prompt``):
  an id, the question, and for a number its unit and range;
- the dashboard shows it and writes the answer to ``PATH`` as JSON,
  ``{"id": ..., "value": ...}`` for a number, ``{"id": ..., "answer": true}``
  for a yes or no, ``{"id": ..., "cancel": true}`` to stop the measurement;
- this process reads ``PATH`` until an answer with the prompt's id is there.

An answer is taken only for the prompt it names, so an answer left from an
earlier prompt can never answer the next one. A number is checked here as at
the rig (finite, inside the range); a wrong one is asked again with the
reason, under a new id. The rig's window, when it is already open, says that
the answer is awaited on the dashboard, so nobody waits at a keyboard that is
no longer listened to. Stopping the run (the dashboard's Stop) ends a wait as
it ends any prompt.

Arming the reward is still a person's explicit yes; it is given on the
dashboard instead of with the Y key. A value given in advance with
``--measure-input`` is still used without asking, as before.
"""

from __future__ import annotations

import json
import math
import time
import uuid
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from alhazen.modes.measure_jobs import OperatorCancelled

# The file the dashboard writes, in the run's folder beside the status file.
ANSWERS_FILE = "measure-answers.json"
# How often the file is looked at while a prompt waits. The live monitor's
# idle work runs on every pass, as it does while the rig's window waits.
POLL_S = 0.05
# A file larger than this is not an answer.
MAX_ANSWER_BYTES = 4096
ON_THE_DASHBOARD = "Answer on the experiment dashboard (Measure rig)."

Prompt = dict[str, Any]


def _stamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def read_answer(path: Path) -> dict[str, Any] | None:
    """The answer file's content, or None when there is none or it is not one."""
    try:
        if not path.is_file() or path.stat().st_size > MAX_ANSWER_BYTES:
            return None
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def as_number(raw: Any) -> float | None:
    """A typed answer as a finite number, or None."""
    if isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        value = float(raw)
    elif isinstance(raw, str):
        try:
            value = float(raw.strip())
        except ValueError:
            return None
    else:
        return None
    return value if math.isfinite(value) else None


class AnswerFileOperator:
    """The operator, through the dashboard: see the module docstring.

    ``publish`` puts a prompt in the run's status file (None clears it).
    ``show`` writes on the rig's window when it is open (never opens it).
    ``tell`` goes to ``window`` when one is given: what a job tells the room
    belongs on the rig's screen. ``idle``, ``sleep`` and ``new_id`` are
    injected for tests and for the live monitor.
    """

    def __init__(
        self,
        path: Path,
        publish: Callable[[Prompt | None], None],
        *,
        window: Any = None,
        show: Callable[[str], None] | None = None,
        idle: Callable[[], None] | None = None,
        sleep: Callable[[float], None] = time.sleep,
        new_id: Callable[[], str] | None = None,
    ) -> None:
        self._path = Path(path)
        self._publish = publish
        self._window = window
        self._show = show
        self._idle = idle
        self._sleep = sleep
        self._new_id = new_id or (lambda: uuid.uuid4().hex[:12])

    def tell(self, prompt: str) -> None:
        if self._window is not None:
            self._window.tell(prompt)
        elif self._show is not None:
            self._show(prompt)

    def _ask(self, prompt: Prompt) -> dict[str, Any]:
        """Publish ``prompt`` and wait for the answer that names it."""
        self._publish(prompt)
        if self._show is not None:
            self._show(f"{prompt['text']}\n\n{ON_THE_DASHBOARD}")
        while True:
            if self._idle is not None:
                self._idle()
            answer = read_answer(self._path)
            if answer is not None and answer.get("id") == prompt["id"]:
                return answer
            self._sleep(POLL_S)

    def ask_number(self, key: str, prompt: str, *, unit: str, low: float, high: float) -> float:
        problem: str | None = None
        try:
            while True:
                answer = self._ask(
                    {
                        "id": self._new_id(),
                        "key": key,
                        "kind": "number",
                        "text": prompt,
                        "unit": unit,
                        "low": low,
                        "high": high,
                        "problem": problem,
                        "asked": _stamp(),
                    }
                )
                if answer.get("cancel"):
                    raise OperatorCancelled(f"stopped on the dashboard at the prompt for {key}")
                value = as_number(answer.get("value"))
                if value is None:
                    problem = f"{answer.get('value')!r} is not a number."
                elif not low <= value <= high:
                    problem = f"{value:g} is outside {low:g} to {high:g}."
                else:
                    return value
        finally:
            self._publish(None)

    def confirm(self, key: str, prompt: str) -> bool:
        try:
            answer = self._ask(
                {
                    "id": self._new_id(),
                    "key": key,
                    "kind": "confirm",
                    "text": prompt,
                    "asked": _stamp(),
                }
            )
        finally:
            self._publish(None)
        return answer.get("answer") is True and not answer.get("cancel")


def write_answer(path: Path, prompt_id: str, answer: dict[str, Any]) -> dict[str, Any]:
    """The dashboard's side: write one answer for the prompt ``prompt_id``.

    ``answer`` is ``{"value": <number or text>}``, ``{"answer": bool}`` or
    ``{"cancel": true}``; anything else is refused. Written atomically, so the
    measuring process never reads half of it.
    """
    from alhazen.data.atomic import replace_atomically

    if not isinstance(prompt_id, str) or not 0 < len(prompt_id) <= 64:
        raise ValueError("Say which prompt this answers")
    if not isinstance(answer, dict):
        raise ValueError("Send the answer as an object")
    if answer.get("cancel") is True:
        record: dict[str, Any] = {"cancel": True}
    elif isinstance(answer.get("answer"), bool):
        record = {"answer": answer["answer"]}
    elif (
        "value" in answer
        and isinstance(answer["value"], (int, float, str))
        and not isinstance(answer["value"], bool)
    ):
        value = answer["value"]
        if isinstance(value, str) and len(value) > 64:
            raise ValueError("That answer is too long")
        record = {"value": value}
    else:
        raise ValueError("Send a value, a yes or no, or cancel")
    payload = {"id": prompt_id, **record, "at": _stamp()}
    path.parent.mkdir(parents=True, exist_ok=True)
    replace_atomically(path, json.dumps(payload))
    return payload
