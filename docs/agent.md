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
| `--brief TEXT` or `--methods FILE` | The description: one of the two. At most 40,000 characters (a methods section fits); longer text is refused, never cut, and goes in `--attach`. |
| `--attach FILE` | A file sent with every request and kept unchanged in the experiment under `stimuli/attachments/` (repeatable, at most 10). Text is excerpted into the request; images are sent to models that read images. |
| `--provider`, `--model` | `anthropic`, `openai` or `google`, and that provider's model id. |
| `--out DIR` | Where the experiment is written. It must be missing or empty. |
| `--spec FILE` | Replace the experiment guidance while keeping the alhazen reference. |
| `--knowledge FILE` | Replace both packaged texts with one guide. Cannot be used with `--spec`. |
| `--base-url URL` | A compatible provider gateway (see below). |
| `--json` | Print the report as JSON on standard output instead of a summary. |

**The key** is read from the provider's usual environment variable
(`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, and `GEMINI_API_KEY` or
`GOOGLE_API_KEY`) and from nowhere else. It is not an argument, it is sent
only with the provider request, and it is never printed, logged or written.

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
built.report     # provider, model, stop, usage, generation, checks, knowledge, endpoint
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
    - *execution*, only inside an operating-system sandbox (see below): the
      experiment's own tests, a simulated session per parameter file, and the
      completed session compared with what the plan expected.
5. **Repairs.** Failures go back to the model at most twice, each rewriting
   only the files that must change. An experiment whose problems remain is not
   returned.

### The sandbox

Generated code runs on your computer, so it runs only inside
[bubblewrap](https://github.com/containers/bubblewrap) on Linux
(`apt install bubblewrap`), and only after a self-test has seen each of these
hold inside it:

- **No network.**
- **Writes** only in the check's own temporary folder and a private `/tmp`,
  both discarded afterwards. The sandbox's root and everything else are
  read-only.
- **Reads** only of the system's program and library folders (`/usr`, `/bin`,
  `/lib*`, the loader's files in `/etc`), the Python interpreter with its
  packages, and the check folder. Your home directory, other disks and mounts
  are not in the sandbox at all. "The interpreter with its packages" means
  its installation folders, its standard library and site-packages, and the
  package folders of an editable alhazen (or of an editable package alhazen
  needs), found from where those are installed. The folder you start from, a
  script's folder and `PYTHONPATH` folders are never included, even though
  Python can import from them. If alhazen itself can only be imported from
  such a folder (a copy that is not installed), the sandbox is refused with
  that reason and only the static checks run.
- A rebuilt environment with no keys or tokens in it, limits on CPU time,
  file size and open files, a time limit per step and for the whole check.

The self-test tries a write and a read outside the check folder, a write
inside it, the network and `import alhazen`. It also looks, from inside, at
where you stand: your home directory, the folder you started from and every
folder on Python's import path must not be visible, apart from the
interpreter's and the packages' own folders, which it works out by itself
and does not take from the list of folders the sandbox was given. If any
answer is wrong, the sandbox is not used. What the checks read back afterwards (trial files, the
session log, pytest's report) must be regular files inside the check folder:
links, linked folders, FIFOs and devices are not read, and each session's
records are read only from that session's own folder. A step's output is
read with a fixed memory bound; its last 6,000 characters go to the model
when a repair is asked for.

| Host | What runs |
| --- | --- |
| Linux with bubblewrap that passes the self-test | static and execution checks |
| Linux without bubblewrap, or where the self-test fails | static checks only |
| macOS | static checks only |
| Windows | static checks only |

Where nothing is executed, `alhazen build` says
`Static checks only: <reason>`, and the report's `checks.execution.ran` is
`false` with the same reason. There is no weaker fallback.

When an execution check has failed, the experiment is returned only after the
checks have run again and passed. If the time left does not allow that run,
the build stops with the last failure and says it could not be rechecked.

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
| `endpoint` | `default` or `custom`; never the URL or headers. |

## The guide

The model receives three texts in each plan, batch and repair request:

- The rules of engagement in `alhazen.agent.prompts`: the role, starter, writable
  files and answer format.
- `alhazen/agent/knowledge/reference.md`: the alhazen repository layout, formats
  and interfaces.
- `alhazen/agent/knowledge/spec.md`: guidance on implementing and testing an experiment.

`--spec FILE` replaces only the spec. `--knowledge FILE` still replaces both the
reference and spec with a single guide. In Python, `spec=` and `knowledge=` each
take a `Path` to read or the text itself as a `str`. They cannot be used together.

With separate texts, `knowledge.sha256` is the hash of the combined guide and
`knowledge.source` is `packaged`. The report also gives `reference_sha256`,
`spec_sha256` and `spec_source` (`packaged`, `text` or the spec file path) in
the same entry. With a single replacement guide, `sha256` and `source` describe
that guide as before, and the three separate-text fields are empty.

## Provider endpoint

Set `alhazen build --base-url URL` to use a compatible gateway. If the option is
absent, the command uses `ALHAZEN_AGENT_BASE_URL` when set. In Python use
`build(..., base_url=...)`. The provider's own path is appended to the URL
after removing trailing slashes (for example, Anthropic uses `/v1/messages`).
Only use a gateway you trust with the provider key and the experiment description.

Python also accepts `headers=`: a mapping that overrides request headers, or a
zero-argument callable returning a mapping. The agent calls it before each
request so it can supply rotating tokens. Build diagnostics redact the endpoint
URL, its path, the provider key, and individual path segments and header values
of at least 16 characters, excluding public provider constants and content
types. Structured report fields are preserved; the endpoint is recorded as
`endpoint: default` or `endpoint: custom`.
