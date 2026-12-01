"""What a console says about a stop the dashboard asked for.

The dashboard stops a run with an interrupt. An alhazen that knows this ends
with one line, "Stopped from the dashboard". A project pinned to an older
alhazen ends with the interrupt's own traceback instead, which reads as a
crash. The log file is left as written; this only tells the page which of
its lines are that traceback, so the page can fold them away under the line.
"""

from __future__ import annotations

import re
from typing import Any

STOP_LINE = "Stopped from the dashboard"
# The statuses of a run the dashboard itself interrupted (Workspace.stop).
STOPPED = frozenset({"stopping", "cancelled", "killed"})

_START = "Traceback (most recent call last):"
# multiprocessing names the child above its traceback.
_PROCESS = re.compile(r"^Process \S.*:$")
_CHAIN = (
    "During handling of the above exception, another exception occurred:",
    "The above exception was the direct cause of the following exception:",
)
_INTERRUPT = re.compile(r"^KeyboardInterrupt(:.*)?$")


def _traceback_end(lines: list[str], start: int) -> tuple[int, str] | None:
    """The line that names the exception of the traceback starting at ``start``."""
    for index in range(start + 1, len(lines)):
        line = lines[index]
        if line and not line[0].isspace():
            return index, line
    return None


def interrupt_tracebacks(log: str) -> list[list[int]]:
    """Each KeyboardInterrupt traceback in ``log``, as [first, last] line numbers.

    Lines are those of ``log.split("\\n")``. A chain of tracebacks counts by
    its last exception, so an error raised while handling the interrupt is
    not taken for the interrupt. A traceback cut off before its exception
    line (the run is still writing it) is left alone.
    """
    lines = [line.rstrip("\r") for line in log.split("\n")]
    found: list[list[int]] = []
    index = 0
    while index < len(lines):
        if lines[index] != _START:
            index += 1
            continue
        first = index - 1 if index and _PROCESS.match(lines[index - 1]) else index
        ended = _traceback_end(lines, index)
        while ended is not None:
            # A chained traceback: blank, the connecting sentence, blank, Traceback.
            after = ended[0] + 1
            while after < len(lines) and not lines[after]:
                after += 1
            if (
                after + 1 < len(lines)
                and lines[after] in _CHAIN
                and _START in lines[after + 1 : after + 3]
            ):
                ended = _traceback_end(lines, lines.index(_START, after + 1))
            else:
                break
        if ended is None:
            break
        last, exception = ended
        if _INTERRUPT.match(exception):
            found.append([first, last])
        index = last + 1
    return found


def stop_report(run: dict[str, Any], log: str) -> dict[str, Any] | None:
    """For a run the dashboard stopped: the tracebacks to fold, and the line to add.

    None for any other run: a KeyboardInterrupt the dashboard did not cause
    (Ctrl-C in a terminal, a failure) stays in the console as it was written.
    """
    if run.get("status") not in STOPPED:
        return None
    said = any(line.strip() == STOP_LINE for line in log.split("\n"))
    return {
        "folds": interrupt_tracebacks(log),
        # A run that was killed has its own last line, and one still stopping
        # has not ended; only a clean stop that did not say so gets the line.
        "line": STOP_LINE if run.get("status") == "cancelled" and not said else None,
    }
