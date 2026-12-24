"""The experiment-building agent: a methods description in, a runnable experiment out.

``build()`` asks an AI provider, with the caller's own key, to plan and write an alhazen
experiment on the ``alhazen new`` starter (or to change an existing one from its files),
checks what comes back and returns the files with a report. It writes nothing and needs no
account, service or web server; ``alhazen build`` is the same thing from a shell.

- ``builder``: ``build()`` and its result, ``Built``.
- ``drafts``: the bounded plan, batch and repair requests, and the whole-draft limits.
- ``prompts`` and ``knowledge/``: the rules of engagement, alhazen reference and experiment
  spec. The spec can be replaced per build; the report records the hashes of the guide.
- ``contracts`` (static checks, nothing executed), ``isolated`` (the experiment's own tests
  and a simulated session inside a process sandbox) and ``sessions`` (the completed
  session compared with what the plan expected).
- ``providers``: each provider's wire format, over ``urllib``. ``attachments``: files that
  go with a request. ``checks``: the path, size and content rules of the result.

Nothing here is imported by ``import alhazen``; the names below load on first use.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from alhazen.agent.attachments import Attachment
    from alhazen.agent.builder import Built, build
    from alhazen.agent.drafts import DraftStopped
    from alhazen.agent.isolated import Checker
    from alhazen.agent.providers import ProviderError

_LAZY = {
    "Attachment": "alhazen.agent.attachments",
    "Built": "alhazen.agent.builder",
    "build": "alhazen.agent.builder",
    "DraftStopped": "alhazen.agent.drafts",
    "Checker": "alhazen.agent.isolated",
    "ProviderError": "alhazen.agent.providers",
}


def __getattr__(name: str) -> Any:
    module = _LAZY.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    import importlib

    value = getattr(importlib.import_module(module), name)
    globals()[name] = value
    return value


__all__ = ["Attachment", "Built", "Checker", "DraftStopped", "ProviderError", "build"]
