"""Helpers for the tests of ``alhazen.agent``: a neutral experiment, fake provider openers
and a bench that calls ``build()`` and keeps what it returns. Nothing reaches a network."""

from __future__ import annotations

import io
import json
import urllib.error
from collections.abc import Callable, Sequence
from typing import Any

from alhazen.agent import builder
from alhazen.agent.attachments import Attachment
from alhazen.platform_client.errors import NotFound

KEY = "sk-secret-key-123"
ME = "me"

EXPERIMENT = {
    "pyproject.toml": b'[project]\nname = "dots"\nversion = "1.2.0"\n',
    "run.py": b'PARAMETERS = {\n    "main": "configs/task.yaml",\n}\n',
    "configs/task.yaml": b"n_trials: 40\ncoherence: 0.25\n",
    "README.md": b"# Dots\n\nA neutral test experiment: random dots, one choice.\n",
}


def experiment(**changes: bytes) -> dict[str, bytes]:
    files = dict(EXPERIMENT)
    files.update(changes)
    return files


class FakeOpener:
    """A urlopen stand-in: records every request, answers from a script. A list of answers
    is used in turn (the last one repeats)."""

    def __init__(self, answers: dict[str, Any]):
        self.answers = answers
        self.requests: list[Any] = []

    def __call__(self, request: Any, timeout: float):  # type: ignore[no-untyped-def]
        self.requests.append(request)
        key = ("POST " if request.data else "GET ") + request.full_url.split("?")[0]
        answer = self.answers[key]
        if isinstance(answer, list):
            answer = answer.pop(0) if len(answer) > 1 else answer[0]
        if isinstance(answer, Exception):
            raise answer
        return _Response(answer)


class _Response:
    def __init__(self, body: Any):
        self.body = json.dumps(body).encode()

    def read(self, n: int = -1) -> bytes:
        return self.body

    def __enter__(self) -> _Response:
        return self

    def __exit__(self, *a: Any) -> None:
        return None


def http_error(code: int, body: Any) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(
        "https://x", code, "refused", {}, io.BytesIO(json.dumps(body).encode())
    )


def openai_answers(*bodies: Any, stop: str = "stop") -> list[dict[str, Any]]:
    """OpenAI chat answers holding ``bodies`` (JSON-encoded unless text), one per request."""
    return [
        {
            "model": "gpt-5",
            "choices": [
                {
                    "message": {"content": b if isinstance(b, str) else json.dumps(b)},
                    "finish_reason": stop,
                }
            ],
        }
        for b in bodies
    ]


def planned(*paths: str, delete: list[str] | None = None, summary: str = "") -> dict[str, Any]:
    body: dict[str, Any] = {"summary": summary, "files": [{"path": p, "purpose": p} for p in paths]}
    if delete is not None:
        body["delete"] = delete
    return body


class Shelf:
    """Where a bench keeps what ``build()`` returned: finished experiments by id, and the
    existing experiments a change starts from. A refused draft leaves it untouched."""

    def __init__(self) -> None:
        self.kept: dict[str, dict[str, bytes]] = {}
        self.existing: dict[tuple[str, str], dict[str, Any]] = {}

    def add(
        self,
        owner: str,
        name: str,
        files: dict[str, bytes],
        *,
        title: str = "Dots",
        version: str = "1.2.0",
    ) -> None:
        self.existing[(owner, name)] = {"title": title, "version": version, "files": dict(files)}

    def forks(self, who: Any = None) -> dict[str, dict[str, bytes]]:
        return dict(self.kept)

    def files(self, made_id: str) -> dict[str, bytes]:
        return self.kept[made_id]


class Bench:
    """Calls ``build()`` the way a caller with a saved key would, and records each result.
    ``saved`` lists what was kept (``new`` or ``change``), so a test can say nothing was."""

    def __init__(
        self,
        shelf: Shelf,
        *,
        clock: Callable[[], float] | None = None,
        checker: Any = None,
        checker_reason: str = builder.NO_CHECKER,
        key: str = KEY,
        opener: Any = None,
        saved: list[str] | None = None,
    ) -> None:
        self.shelf = shelf
        self.clock = clock
        self.checker = checker
        self.checker_reason = checker_reason
        self.key = key
        self.opener = opener
        self.saved = saved if saved is not None else []

    def _build(self, kind: str, **request: Any) -> dict[str, Any]:
        extra: dict[str, Any] = {} if self.clock is None else {"clock": self.clock}
        built = builder.build(
            provider="openai",
            model="gpt-5",
            key=self.key,
            opener=self.opener,
            checker=self.checker,
            checker_reason=self.checker_reason,
            **extra,
            **request,
        )
        made_id = f"{kind}-{len(self.shelf.kept) + 1}"
        self.shelf.kept[made_id] = built.files
        self.saved.append(kind)
        return {"id": made_id, "summary": built.summary, "files": built.files, **built.report}

    def new_experiment(
        self, who: Any, title: str, brief: str, *, files: Sequence[Attachment] = ()
    ) -> dict[str, Any]:
        return self._build("new", title=title, brief=brief, files=files)

    def fork_experiment(
        self, who: Any, owner: str, name: str, brief: str, *, files: Sequence[Attachment] = ()
    ) -> dict[str, Any]:
        found = self.shelf.existing.get((owner, name))
        if found is None:
            raise NotFound("No such experiment")
        return self._build(
            "change",
            title=found["title"],
            version=found["version"],
            base=found["files"],
            brief=brief,
            files=files,
        )
