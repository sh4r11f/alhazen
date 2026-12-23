# Building an experiment from a description

`alhazen.agent` turns a title and a description of an experiment (a few
sentences, or a methods section) into a runnable alhazen experiment: the
repository `alhazen new` writes, with the task, its parameter files, tests,
instructions and documentation written for that experiment. It asks an AI
provider with **your own API key**, checks what comes back, and gives you the
files. It needs no account, service or web server.

What the checks prove is that the software runs. They say nothing about
whether the design is scientifically valid: read the result before a subject
sees it.

## From a shell

```bash
export ANTHROPIC_API_KEY=...        # or OPENAI_API_KEY, or GEMINI_API_KEY
alhazen build --title "Tilt discrimination" \
    --methods methods.txt \
    --provider anthropic --model claude-sonnet-4-6 \
    --out tilt-discrimination
```

| Argument | Meaning |
| --- | --- |
| `--title` | The experiment's name. The package, task class and task name follow from it, as with `alhazen new`. |
| `--brief TEXT` or `--methods FILE` | The description: one of the two. Both are bounded at 6,000 characters; longer material goes in `--attach`. |
| `--attach FILE` | A file sent with every request and kept unchanged in the experiment under `stimuli/attachments/` (repeatable, at most 10). Text is excerpted into the request; images are sent to models that read images. |
| `--provider`, `--model` | `anthropic`, `openai` or `google`, and that provider's model id. |
| `--out DIR` | Where the experiment is written. It must be missing or empty. |
| `--knowledge FILE` | A guide to use in place of the packaged one (below). |
| `--json` | Print the report as JSON on standard output instead of a summary. |

**The key** is read from the provider's usual environment variable
(`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, and `GEMINI_API_KEY` or
`GOOGLE_API_KEY`) and from nowhere else. It is not an argument, it is sent
only to that provider's API, and it is never printed, logged or written.

**A failed draft writes nothing.** When the provider refuses, an answer is
cut off, a limit is reached or the checks still fail after the repairs, the
command exits 1 with the reason and what was spent, and `--out` is not
created.

## From Python

```python
from pathlib import Path

from alhazen.agent import Attachment, Checker, build

checker, why_not = Checker.detect()      # None where the host has no sandbox
built = build(
    title="Tilt discrimination",
    brief=Path("methods.txt").read_text(encoding="utf-8"),
    files=[Attachment("timeline.png", Path("timeline.png").read_bytes(), "image/png")],
    provider="anthropic",
    model="claude-sonnet-4-6",
    key="...",                           # yours; build() keeps no copy
    checker=checker,
    checker_reason=why_not,
)
built.files      # {"run.py": b"...", "src/tilt_discrimination/task.py": b"...", ...}
built.summary    # what was built and what was assumed
built.report     # provider, model, stop, usage, generation, checks, knowledge
```

`build()` writes nothing: saving `built.files` is yours. A draft that does not
finish raises `alhazen.agent.DraftStopped`.

To **change an existing experiment**, pass its files as `base`
(`{relative path: bytes}`), with `title` and `version` naming it and `brief`
saying how the copy should differ. The plan then lists the files to rewrite
and to delete, and the result is the whole changed experiment. Problems the
experiment already had are reported, not blamed on the change.

## How a draft is made

1. **The starter.** A new experiment begins from `alhazen new`'s repository.
   `pyproject.toml`, `run.py`, the rig files, `.gitignore` and the package's
   `__init__.py` are the starter's, byte for byte; the model never writes them.
2. **The plan.** One request asks for the files to write, each with its
   purpose, and, for a finite task with fixed conditions, what one whole
   simulated session must record.
3. **The files**, in batches of at most three. A batch cut off at the model's
   output limit is never parsed; it is asked again in halves.
4. **The checks**, on the assembled experiment:
    - *static*, on every host, nothing executed: imports between the files,
      names alhazen does not have, simulated devices and overridden methods
      against alhazen's own signatures;
    - *execution*, only inside an operating-system sandbox (bubblewrap or
      Linux user namespaces: no network, the home directory hidden, a rebuilt
      environment with no keys in it): the experiment's own tests, a simulated
      session per parameter file, and the completed session compared with what
      the plan expected.
5. **Repairs.** Failures go back to the model at most twice, each rewriting
   only the files that must change. An experiment whose problems remain is not
   returned.

Where no sandbox is available (macOS, Windows, a Linux without user
namespaces) nothing is executed. The static checks still run, `alhazen build`
says `Static checks only: <reason>`, and the report's `checks.execution.ran`
is `false` with the same reason.

One draft is bounded as a whole: 32 requests, 2,000,000 input and 256,000
output tokens, and 40 minutes, counted over every request including failed
ones (`alhazen.agent.drafts`).

## The report

| Key | Holds |
| --- | --- |
| `provider`, `model`, `stop` | Who answered, and why the last answer stopped. |
| `usage` | Input and output tokens of every request together. |
| `generation` | Requests, each attempt and its outcome, the limits, the files written and deleted, and the starter's package, task and fixed files. |
| `checks` | `static`, `execution` (whether it ran, each step), `session` (the expected-versus-completed comparison), `repairs`, and `line`: one sentence saying which checks ran and passed. |
| `knowledge` | `sha256` of the guide's text and its `source`: `packaged`, `text` or the file's path. |

## The guide

Every prompt ends with one Markdown guide to writing an alhazen experiment:
`alhazen/agent/knowledge/experiment-anatomy.md`, shipped in the package.
`--knowledge FILE` (or `knowledge=` in Python: a `Path` to read, or the text
itself as a `str`) uses another guide in its place for that build, in the
plan, batch and repair requests alike. The report records the sha256 of the
text that was used, so builds made with different versions of the guide can be
told apart and compared.
