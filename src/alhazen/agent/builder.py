"""``build()``: one experiment from a title and a description, without a service.

The caller gives a title, the description (a brief or a methods section), optional attached
files, and the provider, model and key to ask with. ``build`` assembles the draft's job,
has it planned, written, checked and repaired in bounded requests (``drafts.generate``),
runs the final checks of the assembled files and returns them with the report. With
``base`` (an existing experiment's files) it plans and writes a change to that experiment
instead. Nothing is written to disk and nothing is kept: saving the files is the caller's.

The decision this module hides is how a request becomes a ``drafts.Job`` and what the final
checks of the assembled files are, so a command line and a service share one implementation.
"""

from __future__ import annotations

import hashlib
import os
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeVar

from alhazen.agent import attachments, drafts, providers
from alhazen.agent import prompts as _prompts
from alhazen.agent.checks import apply_change, check_draft_files
from alhazen.platform_client.errors import InvalidRequest

# A methods section runs to tens of thousands of characters; longer text is refused, never cut.
MAX_BRIEF_CHARS = 40_000
NO_CHECKER = "no process sandbox was configured for this host"
PACKAGED_KNOWLEDGE = "packaged"

_T = TypeVar("_T")


@dataclass(frozen=True)
class Built:
    """What ``build`` returns: the experiment's files and how they were made.

    ``files`` is the whole repository, path to bytes. ``report`` holds ``provider``,
    ``model``, ``stop``, ``usage`` (input and output tokens of every request together),
    ``generation`` (requests, attempts, limits, the files written and deleted, the starter),
    ``checks`` (static and sandbox checks, the completed-session comparison, and the line
    that says which of them ran) and ``knowledge`` (``sha256`` and ``source`` of the guide
    the prompts carried)."""

    files: dict[str, bytes]
    summary: str
    report: dict[str, Any]


def clean_title(title: Any) -> str:
    """``title`` with its whitespace collapsed; InvalidRequest when nothing is left."""
    out = " ".join(str(title or "").split())
    if not out:
        raise InvalidRequest("Name the experiment")
    return out


def clean_brief(brief: Any, *, change: bool = False, limit: int = MAX_BRIEF_CHARS) -> str:
    """The description, stripped and bounded: at most ``limit`` characters (a caller with a
    tighter bound of its own passes it). A longer one is refused whole, never shortened."""
    out = str(brief or "").strip()
    if not out:
        raise InvalidRequest(
            "Say what should change, in a few sentences"
            if change
            else "Describe the experiment in a few sentences"
        )
    if len(out) > limit:
        raise InvalidRequest(
            f"The description is {len(out):,} characters long; at most {limit:,} are accepted. "
            "Shorten it, or attach the full text as a file"
        )
    return out


def read_knowledge(knowledge: str | os.PathLike[str] | None) -> tuple[str, dict[str, str]]:
    """The guide a build's prompts carry and what the report says of it.

    ``None`` is the packaged guide, a ``str`` is the guide's text itself, and a path
    (``pathlib.Path`` or another ``os.PathLike``) is a UTF-8 file to read. Returns the text
    and ``{"sha256": <of the UTF-8 text>, "source": "packaged" | "text" | <the path>}``."""
    text, source = _read_guide(knowledge, _prompts.knowledge, "knowledge")
    return text, {"sha256": _sha256(text), "source": source}


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _read_guide(
    value: str | os.PathLike[str] | None, packaged: Callable[[], str], label: str
) -> tuple[str, str]:
    if value is None:
        text, source = packaged(), PACKAGED_KNOWLEDGE
    elif isinstance(value, str):
        text, source = value, "text"
    else:
        path = Path(value)
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as error:
            raise InvalidRequest(f"The {label} file {path} cannot be read: {error}") from None
        source = str(path)
    if not text.strip():
        raise InvalidRequest(f"The {label} text is empty")
    return text, source


def _guides(
    knowledge: str | os.PathLike[str] | None, spec: str | os.PathLike[str] | None
) -> tuple[str | None, str | None, dict[str, str]]:
    if knowledge is not None:
        if spec is not None:
            raise InvalidRequest("Pass either knowledge or spec, not both")
        guide, report = read_knowledge(knowledge)
        return guide, None, {**report, "reference_sha256": "", "spec_sha256": "", "spec_source": ""}
    spec_text, source = _read_guide(spec, _prompts.spec, "spec")
    return (
        None,
        spec_text,
        {
            "sha256": _sha256(_prompts.knowledge(spec_text=spec_text)),
            "source": PACKAGED_KNOWLEDGE,
            "reference_sha256": _sha256(_prompts.reference()),
            "spec_sha256": _sha256(spec_text),
            "spec_source": source,
        },
    )


def build(
    *,
    title: str,
    brief: str,
    files: Sequence[attachments.Attachment] = (),
    provider: str,
    model: str,
    key: str,
    checker: Any = None,
    checker_reason: str = NO_CHECKER,
    knowledge: str | os.PathLike[str] | None = None,
    spec: str | os.PathLike[str] | None = None,
    base_url: str | None = None,
    headers: providers.Headers | None = None,
    base: Mapping[str, bytes] | None = None,
    version: str | None = None,
    opener: providers.Opener | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> Built:
    """Draft the experiment ``brief`` describes and return its files and report.

    ``brief`` is the person's own words: a short description or a methods section.
    ``files`` are attachments that go with every request (text is excerpted, images are sent
    to models that read them, and each file is kept unchanged in the result). ``key`` is the
    caller's own key for ``provider``; it goes with that provider's request and is never part of
    the result. ``checker`` is a sandboxed runner (``isolated.Checker.detect()``); without
    one only the static checks run and the report says why (``checker_reason``).
    ``spec`` replaces the experiment guidance; ``knowledge`` replaces it and the reference
    together. Both accept a path to read or text, and cannot be used together.
    ``base_url`` sends requests to a compatible gateway. ``headers`` overrides request headers
    and can be a mapping or a zero-argument callable called before each request.

    With ``base``, the files of an existing experiment, the result is that experiment
    changed as ``brief`` says (``title`` and ``version`` name it in the request); attached
    files may not replace its files.

    A draft that is refused, incomplete or fails its checks raises ``drafts.DraftStopped``
    (an ``InvalidRequest``) with the reason and what was spent; a provider failure inside a
    draft is reported the same way. Nothing is returned in part."""
    changing = base is not None
    # An existing experiment is named as it names itself; only a new one needs a title.
    title = str(title or "") if changing else clean_title(title)
    brief = clean_brief(brief, change=changing)
    providers.provider(provider)
    if not str(key or ""):
        raise InvalidRequest("An API key for the provider is required")
    guide, spec_text, guide_report = _guides(knowledge, spec)
    uploads = attachments.prepare(files)
    images = (
        tuple(f for f in uploads if f.image) if providers.supports_images(provider, model) else ()
    )
    common: dict[str, Any] = dict(
        provider_id=provider,
        key=key,
        model=model,
        images=images,
        opener=opener,
        checker=checker,
        checker_reason=checker_reason,
        knowledge=guide,
        spec=spec_text,
        base_url=base_url,
        headers=headers,
    )
    if base is None:
        sources = attachments.source_files(uploads)
        start = drafts.starter(title)
        job = drafts.Job(
            kind="new",
            ask=(
                f"Experiment title: {title}\n\nWhat it should do (the person's own words):\n{brief}"
            ),
            attachment_text=attachments.prompt(uploads, list(sources)),
            base={p: t.encode("utf-8") for p, t in start.files.items()},
            sources=sources,
            starter=start,
            **common,
        )
        budget = drafts.Budget(clock)
        done = drafts.generate(job, budget)
        combined = {**start.files, **done.written}
        generated = _settle(job, budget, lambda: check_draft_files(combined))
        generated = _settle(job, budget, lambda: attachments.merge_source(generated, sources))
        report = _generation(provider, done, budget, model, job.secrets, starter=start)
    else:
        original = dict(base)
        sources = attachments.source_files(uploads, original)
        job = drafts.Job(
            kind="fork",
            ask=(
                f"Experiment: {title} (version {version or 'unversioned'})\n\n"
                f"How the person's copy should differ (their own words):\n{brief}"
            ),
            attachment_text=attachments.prompt(uploads, list(sources)),
            base=original,
            sources=sources,
            **common,
        )
        budget = drafts.Budget(clock)
        done = drafts.generate(job, budget)
        generated = _settle(
            job, budget, lambda: apply_change(done.written, done.deleted, {**original, **sources})
        )
        if any(generated.get(p) != raw for p, raw in sources.items()):
            raise drafts.DraftStopped(
                drafts.stopped_message(
                    InvalidRequest(
                        "The model attempted to replace or delete an attached source file"
                    ),
                    budget,
                )
            )
        generated = _settle(
            job,
            budget,
            lambda: attachments.merge_source(
                {p: raw for p, raw in generated.items() if p not in sources}, sources
            ),
        )
        report = _generation(provider, done, budget, model, job.secrets)
    report["knowledge"] = guide_report
    report["endpoint"] = "custom" if base_url else "default"
    return Built(files=generated, summary=job.secrets.text(done.summary), report=report)


def _settle(job: drafts.Job, budget: drafts.Budget, check: Callable[[], _T]) -> _T:
    """Run a final check of the assembled files; a refusal says what the draft spent."""
    try:
        return check()
    except InvalidRequest as error:
        raise drafts.DraftStopped(job.secrets.text(drafts.stopped_message(error, budget))) from None


def _generation(
    provider_id: str,
    done: drafts.Outcome,
    budget: drafts.Budget,
    model: str,
    secrets: providers.RequestSecrets,
    *,
    starter: drafts.Starter | None = None,
) -> dict[str, Any]:
    """What a finished draft reports: the provider, the last model and stop, the usage of
    every request together, and how it was made."""
    report = budget.report()
    generation: dict[str, Any] = {
        **report,
        "attempts": [drafts.redact_attempt(attempt, secrets) for attempt in report["attempts"]],
        "files": sorted(done.written),
        "deleted": list(done.deleted),
        "batches": sum(1 for a in report["attempts"] if a.get("outcome") == "written"),
        "cutoffs": sum(1 for a in report["attempts"] if a.get("outcome") == "cut off"),
    }
    if starter is not None:
        generation["starter"] = {
            "package": starter.package,
            "task": starter.task_name,
            "files": starter.fixed(),
        }
    return {
        "provider": provider_id,
        "model": done.last.model or model,
        "stop": done.last.stop,
        "usage": dict(report["usage"]),
        "generation": generation,
        "checks": drafts.redact_checks(done.checks, secrets),
    }
