"""``alhazen build``: draft a runnable experiment from a description, with your own key.

The command reads the title and the description (``--brief`` text or a ``--methods`` file),
asks the provider through ``alhazen.agent.build`` and writes the experiment into ``--out``.
The API key comes from the provider's usual environment variable and from nowhere else: it
is not an argument, and it is never printed, logged or written. A draft that is refused or
fails its checks writes nothing and exits 1 with the reason.

The agent is imported inside ``run``, so starting ``alhazen`` for any other command does not
load it.
"""

from __future__ import annotations

import argparse
import json
import mimetypes
import os
import sys
from pathlib import Path
from typing import Any

# The environment variable each provider's own tools read the key from, first found wins.
KEY_VARIABLES: dict[str, tuple[str, ...]] = {
    "anthropic": ("ANTHROPIC_API_KEY",),
    "openai": ("OPENAI_API_KEY",),
    "google": ("GEMINI_API_KEY", "GOOGLE_API_KEY"),
}


def add_parser(sub: Any) -> None:
    parser = sub.add_parser(
        "build",
        help="draft a runnable experiment from a description, with your own AI provider key",
        description=(
            "Draft an alhazen experiment from a title and a description, check it and write "
            "it to --out. The API key is read from the provider's environment variable "
            + ", ".join(f"{p}: {' or '.join(v)}" for p, v in sorted(KEY_VARIABLES.items()))
            + ". What the checks prove is that the software runs, never that the design is "
            "scientifically valid."
        ),
    )
    parser.add_argument("--title", required=True, help="the experiment's name")
    what = parser.add_mutually_exclusive_group(required=True)
    what.add_argument("--brief", help="what the experiment should do, in a few sentences")
    what.add_argument(
        "--methods", metavar="FILE", help="a UTF-8 text file holding the description instead"
    )
    parser.add_argument(
        "--attach",
        metavar="FILE",
        action="append",
        default=[],
        help="a file to send with the request and keep in the experiment (repeatable)",
    )
    parser.add_argument("--provider", required=True, choices=sorted(KEY_VARIABLES))
    parser.add_argument("--model", required=True, help="the provider's model id")
    parser.add_argument(
        "--base-url", metavar="URL", help="provider gateway (default: ALHAZEN_AGENT_BASE_URL)"
    )
    parser.add_argument(
        "--out", required=True, metavar="DIR", help="where to write (missing or empty folder)"
    )
    guide = parser.add_mutually_exclusive_group()
    guide.add_argument(
        "--knowledge",
        metavar="FILE",
        default=None,
        help="a guide to use in place of the packaged one (its sha256 is in the report)",
    )
    guide.add_argument(
        "--spec", metavar="FILE", help="experiment guidance to use in place of the packaged spec"
    )
    parser.add_argument(
        "--json", action="store_true", help="print the report as JSON instead of a summary"
    )


def _key(provider: str, environ: Any) -> tuple[str, str]:
    for name in KEY_VARIABLES[provider]:
        value = str(environ.get(name) or "").strip()
        if value:
            return value, name
    return "", " or ".join(KEY_VARIABLES[provider])


def _fail(args: argparse.Namespace, reason: str) -> int:
    if args.json:
        print(json.dumps({"ok": False, "error": reason}, indent=2))
    print(f"alhazen build: {reason}", file=sys.stderr)
    return 1


def _write(out: Path, files: dict[str, bytes]) -> None:
    from alhazen.platform_client.safety import safe_relative

    for path, raw in sorted(files.items()):
        target = out / safe_relative(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)


def run(args: argparse.Namespace) -> int:
    from alhazen.agent.providers import RequestSecrets

    base_url = (
        args.base_url if args.base_url is not None else os.environ.get("ALHAZEN_AGENT_BASE_URL")
    )
    secrets = RequestSecrets(base_url)
    out = Path(args.out)
    if out.exists() and (not out.is_dir() or any(out.iterdir())):
        return _fail(
            args, secrets.text(f"{out} exists and is not an empty folder; nothing was written")
        )
    key, variable = _key(args.provider, os.environ)
    if not key:
        return _fail(args, f"no API key: set {variable} in the environment")
    try:
        if args.methods is not None:
            brief = Path(args.methods).read_text(encoding="utf-8")
        else:
            brief = args.brief
        attached = [(Path(name), Path(name).read_bytes()) for name in args.attach]
    except (OSError, UnicodeDecodeError) as error:
        return _fail(args, secrets.text(f"cannot read {error}"))

    from alhazen.agent import builder
    from alhazen.agent.attachments import Attachment
    from alhazen.agent.isolated import Checker
    from alhazen.platform_client.errors import PlatformError

    checker, reason = Checker.detect()
    if checker is None:
        print(secrets.text(f"Static checks only: {reason}."), file=sys.stderr)
    try:
        built = builder.build(
            title=args.title,
            brief=brief,
            files=[
                Attachment(
                    path.name, raw, mimetypes.guess_type(path.name)[0] or "application/octet-stream"
                )
                for path, raw in attached
            ],
            provider=args.provider,
            model=args.model,
            key=key,
            checker=checker,
            checker_reason=reason or builder.NO_CHECKER,
            knowledge=Path(args.knowledge) if args.knowledge else None,
            spec=Path(args.spec) if args.spec else None,
            base_url=base_url,
        )
    except PlatformError as error:
        return _fail(args, secrets.text(str(error).replace(key, "[key]")))
    # The draft took minutes: the folder is checked again, so a build that finished
    # meanwhile is not written over.
    if out.exists() and (not out.is_dir() or any(out.iterdir())):
        return _fail(args, secrets.text(f"{out} is no longer empty; nothing was written"))
    _write(out, built.files)
    report = built.report
    if args.json:
        print(
            json.dumps(
                {"ok": True, "out": secrets.text(str(out)), "summary": built.summary, **report},
                indent=2,
                default=str,
            )
        )
        return 0
    usage = report["usage"]
    print(secrets.text(f"Wrote {len(built.files)} files to {out}"))
    if built.summary:
        print(built.summary)
    line = (report.get("checks") or {}).get("line")
    if line:
        print(f"Checks: {line}")
    print(
        f"{report['provider']} {report['model']}: {report['generation']['requests']} requests, "
        f"{usage['input']:,} input and {usage['output']:,} output tokens"
    )
    knowledge = report["knowledge"]
    print(f"Knowledge: {knowledge['source']} (sha256 {knowledge['sha256']})")
    return 0
