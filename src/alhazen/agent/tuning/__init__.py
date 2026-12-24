"""Facts for comparing two implementations of one experiment: a reference checked by hand
and a candidate. No model is called here, and nothing here judges.

- ``evidence``: run one experiment's sessions inside the process sandbox, on simulated
  time, and record what they did (``collect``, ``Evidence``).
- ``compare``: the measured differences between two such records (``compare``, ``Row``).
- ``inside``: the file that runs in the sandbox, with ``recording`` (the session's clock
  and what it is made to tell) and ``render`` (the off-screen window and its pictures).

``alhazen tune`` is the same from a shell. Nothing here is imported by ``import alhazen``
or ``import alhazen.agent``; the names below load on first use.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from alhazen.agent.tuning.compare import Row, compare
    from alhazen.agent.tuning.evidence import Evidence, Limits, collect, load

_LAZY = {
    "Row": "alhazen.agent.tuning.compare",
    "compare": "alhazen.agent.tuning.compare",
    "Evidence": "alhazen.agent.tuning.evidence",
    "Limits": "alhazen.agent.tuning.evidence",
    "collect": "alhazen.agent.tuning.evidence",
    "load": "alhazen.agent.tuning.evidence",
}


def __getattr__(name: str) -> Any:
    module = _LAZY.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    import importlib

    value = getattr(importlib.import_module(module), name)
    globals()[name] = value
    return value


__all__ = ["Evidence", "Limits", "Row", "collect", "compare", "load"]
