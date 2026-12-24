"""What a session on simulated time is made to tell about itself, as it runs.

Runs inside the sandbox, in the process that runs the experiment's ``run.py``. The session
is the one ``run.py`` builds; ``Taps.wire`` is given the arguments on their way to
``build_session`` and adds only what the evidence needs:

- the clock: an ``alhazen.testing.FakeClock``, which the simulated display advances one
  frame per flip and the runner's waits advance instead of sleeping;
- the task's ``build_trial`` and ``score``, wrapped on the instance: each trial's condition
  as it is built, and its row as it is about to be written;
- the simulated subject's response device, wrapped: every key with the time it was read;
- the event bus, once the session exists: every event.

On the moving clock the two wrapped methods also let time pass, as a real session's
bookkeeping does: a seeded amount per trial, split between the moment the row is written
(``score``) and the moment the next trial is built (``build_trial``).

Everything is appended to one file of JSON lines, so a session that crashes or is stopped
at its time limit leaves what it had recorded until then.
"""

from __future__ import annotations

import contextlib
import importlib
import json
import math
import random
import time
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import Any

from alhazen.core.trial import (
    REWARD_WITHHELD_COLUMN,
    SCHEDULER_RECORD_COLUMNS,
    TRIAL_RECORD_COLUMNS,
)
from alhazen.testing import FakeClock

MAX_DELAY_S = 1.5
MAX_LINES = 400_000
MAX_TEXT = 400
ALHAZEN_COLUMNS = frozenset(
    (*TRIAL_RECORD_COLUMNS, *SCHEDULER_RECORD_COLUMNS, REWARD_WITHHELD_COLUMN)
)


class RecordFull(KeyboardInterrupt):
    """The record reached its line limit: the session is stopped, as a stop is."""


def plain(value: Any, depth: int = 0) -> Any:
    """``value`` as JSON holds it: its own scalars as they are, a numpy scalar as the
    Python one, a mapping or sequence item by item (to a depth of four), anything else as
    bounded text. A float that is not finite goes as text."""
    if value is None or isinstance(value, bool | int | str):
        return value[:MAX_TEXT] if isinstance(value, str) else value
    if isinstance(value, float):
        return value if math.isfinite(value) else repr(value)
    item = getattr(value, "item", None)
    if callable(item) and getattr(value, "shape", None) == ():
        try:
            return plain(item(), depth)
        except (TypeError, ValueError):
            return str(value)[:MAX_TEXT]
    if depth < 4:
        if isinstance(value, Mapping):
            return {str(k)[:MAX_TEXT]: plain(v, depth + 1) for k, v in list(value.items())[:200]}
        if isinstance(value, list | tuple | set | frozenset):
            return [plain(v, depth + 1) for v in list(value)[:200]]
        dump = getattr(value, "model_dump", None)
        if callable(dump):
            try:
                return plain(dump(mode="json"), depth + 1)
            except Exception:
                return str(value)[:MAX_TEXT]
    return str(value)[:MAX_TEXT]


class Stream:
    """The record: one JSON object per line, on the disk as soon as it is written."""

    def __init__(self, path: Path) -> None:
        self._file = path.open("a", encoding="utf-8")
        self._lines = 0

    def write(self, kind: str, **fields: Any) -> None:
        if self._lines >= MAX_LINES:
            return
        self._lines += 1
        full = self._lines == MAX_LINES
        line = {"k": "full"} if full else {"k": kind, **{k: plain(v) for k, v in fields.items()}}
        self._file.write(json.dumps(line, allow_nan=False) + "\n")
        self._file.flush()
        if full:
            raise RecordFull(f"the record reached {MAX_LINES} lines")


class Delays:
    """The time that passes between two trials on the moving clock: for the gap after the
    ``n``-th trial built, one amount between 0 and ``MAX_DELAY_S`` drawn from the seed and
    ``n`` alone, in two parts. The same seed gives two experiments the same amounts."""

    def __init__(self, seed: int, moving: bool) -> None:
        self._seed = seed
        self._moving = moving

    def _parts(self, gap: int) -> tuple[float, float]:
        if not self._moving or gap < 1:
            return 0.0, 0.0
        draw = random.Random(f"alhazen-tuning:{self._seed}:{gap}")
        total = draw.uniform(0.0, MAX_DELAY_S)
        share = draw.random()
        return total * share, total * (1.0 - share)

    def writing(self, n: int) -> float:
        """While the ``n``-th trial's row is written."""
        return self._parts(n)[0]

    def building(self, n: int) -> float:
        """While the ``n``-th trial is built, after the one before it."""
        return self._parts(n - 1)[1]


def columns(record: Mapping[str, Any], condition: frozenset[str]) -> dict[str, dict[str, Any]]:
    """A trial row in four parts: alhazen's own columns, the times of its events
    (``t_<event>``), the condition's parameters and whatever else the experiment wrote."""
    parts: dict[str, dict[str, Any]] = {
        "alhazen": {},
        "times": {},
        "condition": {},
        "experiment": {},
    }
    for key, value in list(record.items())[:400]:
        name = str(key)
        if name in ALHAZEN_COLUMNS:
            parts["alhazen"][name] = value
        elif name in condition:
            parts["condition"][name] = value
        elif name.startswith("t_"):
            parts["times"][name] = value
        else:
            parts["experiment"][name] = value
    return parts


class _KeyTap:
    """The subject's response device, with every key it reports written down."""

    def __init__(self, inner: Any, taps: Taps) -> None:
        self._inner = inner
        self._taps = taps

    def poll(self) -> Any:
        sample = self._inner.poll()
        for key in tuple(getattr(sample, "keys", ()) or ())[:20]:
            self._taps.stream.write(
                "key", n=self._taps.built, key=str(key), t=self._taps.clock.now()
            )
        return sample

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


class Taps:
    """One session's clock and taps. ``before_build(n)`` is called before the ``n``-th trial
    is built (the rendering uses it); ``built`` counts the trials built so far."""

    def __init__(
        self,
        stream: Stream,
        delays: Delays,
        before_build: Callable[[int], None] | None = None,
    ) -> None:
        self.stream = stream
        self.clock = FakeClock()
        self.built = 0
        self.wired = False
        self._delays = delays
        self._before_build = before_build
        self._condition: frozenset[str] = frozenset()
        self._on: dict[str, Callable[[], None]] = {}

    def on(self, name: str, call: Callable[[], None]) -> None:
        """Call ``call`` each time the session emits the event ``name``."""
        self._on[name] = call

    def wire(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        """``build_session``'s arguments as ``run.py`` gave them, with the clock and the
        taps added. Nothing else is changed."""
        out = dict(arguments)
        self.stream.write("settings", **settings(out))
        task = out.get("task")
        if task is not None:
            self._wrap(task)
        if out.get("response") is not None:
            out["response"] = _KeyTap(out["response"], self)
        out["clock"] = self.clock
        self.wired = True
        return out

    def listen(self, runner: Any) -> None:
        """Every event of the session ``runner``, from its bus."""
        bus = getattr(runner, "_bus", None)
        if bus is None or not callable(getattr(bus, "subscribe", None)):
            self.stream.write("note", text="the session has no event bus to listen to")
            return
        bus.subscribe(self._on_event)

    def _on_event(self, event: Any) -> None:
        self.stream.write(
            "event",
            n=self.built,
            trial=event.trial_index,
            name=event.name,
            t=event.t,
            payload=event.payload,
        )
        if event.name in self._on:
            self._on[event.name]()

    def _wrap(self, task: Any) -> None:
        build_trial, score = task.build_trial, task.score

        def recorded_build(setup: Any) -> Any:
            if self._before_build is not None:
                self._before_build(self.built + 1)
            self.built += 1
            delay = self._delays.building(self.built)
            self.clock.advance(delay)
            params = dict(getattr(setup.condition, "params", {}) or {})
            self._condition = frozenset(str(k) for k in params)
            self.stream.write(
                "build",
                n=self.built,
                trial=setup.trial_index,
                attempt=setup.attempt,
                t=self.clock.now(),
                delay=delay,
                condition=params,
            )
            return build_trial(setup)

        def recorded_score(record: dict[str, Any]) -> dict[str, Any]:
            scored = score(record)
            delay = self._delays.writing(self.built)
            self.clock.advance(delay)
            self.stream.write(
                "row",
                n=self.built,
                t=self.clock.now(),
                delay=delay,
                **columns(scored, self._condition),
            )
            return scored

        task.build_trial = recorded_build
        task.score = recorded_score


# Read before the time functions are replaced, so that what these modules bound when they
# were imported (a queue's timeout, a child process's deadline) stays on real time.
_REAL_TIME_FIRST = (
    "asyncio",
    "concurrent.futures",
    "multiprocessing",
    "queue",
    "sched",
    "selectors",
    "socket",
    "subprocess",
    "threading",
)


@contextlib.contextmanager
def session_time(clock: Any) -> Iterator[None]:
    """While this is open, ``time.monotonic`` and ``time.perf_counter`` (and their ``_ns``
    forms) read the session's clock.

    A task's simulated subject usually asks the time itself, by calling one of them or by
    binding it as a default argument when its module is imported. On real time its presses
    would come due against a session that runs on simulated time. ``time.time`` and
    ``time.sleep`` are left alone, and so is everything bound before this opens: the
    standard library's waits, the window's own library, the X server's start. The step's
    limits are kept by the sandbox, outside this process."""
    for name in _REAL_TIME_FIRST:
        with contextlib.suppress(ImportError):
            importlib.import_module(name)
    names = ("monotonic", "perf_counter", "monotonic_ns", "perf_counter_ns")
    real = {name: getattr(time, name) for name in names}

    def seconds() -> float:
        return float(clock.now())

    def nanoseconds() -> int:
        return int(clock.now() * 1e9)

    try:
        for name in names:
            setattr(time, name, nanoseconds if name.endswith("_ns") else seconds)
        yield
    finally:
        for name, function in real.items():
            setattr(time, name, function)


def settings(arguments: Mapping[str, Any]) -> dict[str, Any]:
    """What ``run.py`` gave ``build_session``, as the record keeps it: a value as it is, a
    configuration model as its fields, an object (the task, a device) as its class. The
    rig is the evidence run's own and is not repeated."""
    out: dict[str, Any] = {}
    for name, value in arguments.items():
        if name == "rig":
            continue
        simple = value is None or isinstance(
            value, bool | int | float | str | Mapping | list | tuple
        )
        if simple or callable(getattr(value, "model_dump", None)):
            out[name] = value
        else:
            out[name] = {"class": f"{type(value).__module__}.{type(value).__qualname__}"}
    return out


__all__ = [
    "Delays",
    "RecordFull",
    "Stream",
    "Taps",
    "columns",
    "plain",
    "session_time",
    "settings",
]
