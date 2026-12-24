"""Comparing two implementations of one experiment: a reference checked by hand and a
candidate.

The facts, which call no model and judge nothing:

- ``evidence``: run one experiment's sessions inside the process sandbox, on simulated
  time, and record what they did (``collect``, ``Evidence``).
- ``compare``: the measured differences between two such records (``compare``, ``Row``).
- ``inside``: the file that runs in the sandbox, with ``recording`` (the session's clock
  and what it is made to tell) and ``render`` (the off-screen window and its pictures).

The judgement, which is a model's and is checked against the facts:

- ``golden``: a published experiment's methods text, its reference implementation and
  planted faults, read from a folder kept outside this package (``Golden``).
- ``rubric``: what a review scores, as data, and the score as a pure function.
- ``summary`` and ``review``: one request to a model that fills the rubric from the
  evidence, and the check of its answer.
- ``validation``: reviews run from a golden entry, and whether the reviewer finds the
  entry's planted faults (``review_candidate``, ``validate``).

``alhazen tune`` is the same from a shell. Nothing here is imported by ``import alhazen``
or ``import alhazen.agent``; the names below load on first use.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from alhazen.agent.tuning.compare import Row, compare
    from alhazen.agent.tuning.evidence import Evidence, Limits, collect, load
    from alhazen.agent.tuning.golden import Golden, GoldenError
    from alhazen.agent.tuning.review import Review, ReviewInvalid
    from alhazen.agent.tuning.validation import (
        Reviewer,
        Settings,
        Validation,
        review_candidate,
        validate,
    )

_LAZY = {
    "Row": "alhazen.agent.tuning.compare",
    "compare": "alhazen.agent.tuning.compare",
    "Evidence": "alhazen.agent.tuning.evidence",
    "Limits": "alhazen.agent.tuning.evidence",
    "collect": "alhazen.agent.tuning.evidence",
    "load": "alhazen.agent.tuning.evidence",
    "Golden": "alhazen.agent.tuning.golden",
    "GoldenError": "alhazen.agent.tuning.golden",
    "Review": "alhazen.agent.tuning.review",
    "ReviewInvalid": "alhazen.agent.tuning.review",
    "Reviewer": "alhazen.agent.tuning.validation",
    "Settings": "alhazen.agent.tuning.validation",
    "Validation": "alhazen.agent.tuning.validation",
    "review_candidate": "alhazen.agent.tuning.validation",
    "validate": "alhazen.agent.tuning.validation",
}


def __getattr__(name: str) -> Any:
    module = _LAZY.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    import importlib

    value = getattr(importlib.import_module(module), name)
    globals()[name] = value
    return value


__all__ = [
    "Evidence",
    "Golden",
    "GoldenError",
    "Limits",
    "Review",
    "ReviewInvalid",
    "Reviewer",
    "Row",
    "Settings",
    "Validation",
    "collect",
    "compare",
    "load",
    "review_candidate",
    "validate",
]
