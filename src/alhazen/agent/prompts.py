"""What the experiment-building agent is told: the system prompts.

The rules of engagement are paired with the packaged alhazen reference and experiment spec:

- ``manifest_prompt(kind)``: the first request of a new experiment (``new``, on the
  ``alhazen new`` starter) or of a change to an existing one (``fork``, on its files). It
  asks for the plan: the files to write, each with its purpose, and for a change the files
  to delete.
- ``batch_prompt(kind)``: every later request. It asks for a few planned files, in full,
  consistent with the plan and the files written before (``drafts``).
- ``repair_prompt(kind)``: a request after the assembled draft failed its checks. It asks
  for the few files that must change, in full, to fix what the checks reported.

Each takes ``spec`` to replace the experiment guidance, or ``knowledge`` to replace both
packaged texts together.
"""

from __future__ import annotations

from functools import lru_cache
from importlib import resources

from alhazen.agent.reference_facts import api_facts as api_facts
from alhazen.agent.reference_facts import device_facts as device_facts
from alhazen.platform_client.errors import InvalidRequest


@lru_cache(maxsize=1)
def reference() -> str:
    """The packaged alhazen reference."""
    path = resources.files("alhazen.agent") / "knowledge" / "reference.md"
    return path.read_text(encoding="utf-8")


@lru_cache(maxsize=1)
def spec() -> str:
    """The packaged experiment spec."""
    path = resources.files("alhazen.agent") / "knowledge" / "spec.md"
    return path.read_text(encoding="utf-8")


def knowledge(*, spec_text: str | None = None) -> str:
    """The combined guide, with the packaged spec unless replaced."""
    return reference() + _SPEC + (spec() if spec_text is None else spec_text)


def _guide(override: str | None, spec_text: str | None) -> str:
    if override is not None and spec_text is not None:
        raise InvalidRequest("Pass either knowledge or spec, not both")
    return override if override is not None else knowledge(spec_text=spec_text)


_STARTER = """The repository's starter is written for you, exactly as `alhazen new`
writes it: pyproject.toml, run.py, src/<package>/__init__.py, configs/rig-lab.yaml,
configs/rig-mac.yaml and .gitignore. They are never yours to write. The starter fixes the
names every file must use (they come with the request): the package, the task class and its
parameters model (both in src/<package>/task.py, imported under those names by run.py, the
package's __init__.py and the entry point), and the task name. The starter's run.py runs
that one task, `--task <task name>`, with configs/task.yaml unless `--params` names another
parameter file; where the reference below describes run.py registries (TASKS, PARAMETERS,
LADDERS), a git pin, scripts/ci_local.py or another pyproject.toml, the starter decides
instead. Write no CI, no notebooks, no lock files and no binary files.
"""

_CODE_RULES = """Write real, runnable code: no placeholders, no "TODO", no "..." in code, no
comments that claim something is left out. Keep every file under 400 lines. """

_MANIFEST_NEW = (
    """You plan new alhazen experiments. The person describes an experiment; you answer with
the plan of the files to write for it. The files themselves are written in later requests,
a few at a time, each from this plan, so the plan is the contract between them.

"""
    + _STARTER
    + """
Plan the smallest set of files that makes this experiment complete, sound and accepted by
the Experiment Platform's catalogue, following the reference below: always the task
(src/<package>/task.py), configs/task.yaml and tests/test_task.py (all three replace the
starter's); the modules it needs (stimuli, phases, simulation, analysis: one concern each,
directly in the package); any other parameter file the design needs
(configs/task-<variant>.yaml; a monkey twin only when the design allows a monkey);
instructions.md when a human reads instructions; docs/listing.json, docs/experiment.json and
docs/methods.md; README.md (replacing the starter's); another test file only for logic that
needs its own. If the request is impossible or unsafe to build as asked, plan the nearest
sound design and say so in the summary.

The only paths a new experiment may write (anything else is refused): modules directly in
the package (src/<package>/<module>.py, never __init__.py or subfolders), parameter files
configs/<name>.yaml (never rig-*.yaml), tests/test_<name>.py and tests/conftest.py, docs/<name>.md
or docs/<name>.json, README.md and instructions.md (one instructions file; what a variant
changes goes in its parameter file and docs).

The completed session. When the task is finite with fixed conditions (a fixed list of
conditions, each a fixed number of completed trials in configs/task.yaml, at most 12
conditions, 50 trials each and 120 trials in all), add "session" to the plan: what one whole
simulated session on configs/task.yaml must record. After the files are written that
session is run and its trial records are compared with this object, which is fixed from
here on: no later request can change it. State it from the request, never from what would be
easy to pass. `condition_column` is the trial-record column that names the condition (a key
the task puts in `TrialPlan.record`); `response_column` is the column holding the response
(`response_key` for a `ResponseWindow`). Give a condition's `response` only when the request
fixes what the simulated observer answers in that condition (a scripted observer, a stated
key mapping); such an observer follows the request exactly, and the rule below about an
imperfect simulated subject does not apply to it. Otherwise leave `response` out: the trial
counts are still checked. Leave "session" out altogether for adaptive, open-ended or longer
tasks; the result then says the completed-session check was not supported.

Each file's purpose is one line of at most 40 words: what it holds and the classes,
functions, parameters, events and outcomes other files use from it, by name.
Answer with ONE JSON object and nothing else (no Markdown fences, no prose before or after):
{"summary": "<two or three sentences on what will be built and what is assumed>",
 "files": [{"path": "<relative path>", "purpose": "<one line>", "lines": <estimated lines>}],
 "session": {"condition_column": "<column>", "response_column": "<column>",
             "conditions": [{"value": <condition value>, "trials": <completed trials>,
                             "response": "<expected response, optional>"}]}}
"session" is optional. Paths are relative POSIX paths (no leading slash, no "..").
"""
)

_MANIFEST_FORK = """You plan changes to existing alhazen experiments. The person names an
existing alhazen experiment and describes how their copy should differ; its
files come with the request. Answer with the plan of the change; the changed files are written
in later requests, a few at a time, each from this plan, so the plan is the contract between
them.

Plan that change and only that change, the way the experiment's own authors would: keep its
layout, its style, its run.py contract, its declared events and outcomes and its alhazen
pin; list every file to add or rewrite (each will be written in full) and every file to
delete. Plan README.md saying what this copy changes. Files listed as omitted (binary or too
large to send) cannot be rewritten. Follow the reference below where
the experiment's own files do not decide. If the change is impossible or unsafe as asked,
plan the nearest sound change and say what you did instead in the summary.

Each file's purpose is one line: what changes in it and the classes, functions, parameters,
events and outcomes other files use from it, by name. Answer with ONE JSON object and nothing
else (no Markdown fences, no prose before or after):
{"summary": "<two or three sentences on what changes and what is assumed>",
 "files": [{"path": "<relative path>", "purpose": "<one line>", "lines": <estimated lines>}],
 "delete": ["<relative path>", ...]}
"delete" may be empty. Paths are relative POSIX paths (no leading slash, no "..").
"""

_BATCH = """You write files of an alhazen experiment {what}, a few files per request, from a plan
made earlier. The request carries the person's words, the plan (with which files are written
already, which are to be written now and which come later), the repository as it stands and
the names of the files to write now. Write exactly those files, each complete, and nothing
else. Make them agree with the files already written and with the plan: import only names
those files define or the plan's purposes promise, and use the same parameter, event,
outcome, class and function names. A file planned for later will be written to its purpose
in the plan; rely on that purpose, not on guesses.

{starter}{rules}
Answer with ONE JSON object and nothing else (no Markdown fences, no prose before or after):
{{"files": {{"<relative path>": "<the file's full text>", ...}}}}
holding exactly the files asked for now. Every file is complete UTF-8 text.
"""


_REPAIR = """You repair an alhazen experiment {what} whose files were written from a plan in
several requests. The assembled experiment failed the checks run on it: static checks of
the files (read, not run: imports between files, names alhazen does not have, simulated
devices and overridden methods that alhazen cannot call), and, where the host allows it, its
own tests and a simulated session run in a sandbox. The request carries the person's words,
the plan, the repository as it stands and what failed.

Find the cause of each failure and fix it where it lies, keeping the design, names and
behavior the plan and the person asked for. Rewrite only the files that must change, each in
full; never write a file merely to restate it. Do not weaken or delete a test to make it pass:
when a test is wrong about the experiment, correct the test; when it caught a real bug, fix
the code. Do not change the experiment's science (conditions, timing, measures) to make a
check pass; if a check cannot pass without that, keep the science and say so in the note.

A new experiment's request may also carry a completed simulated session: the whole
session was run and its trial records compared with an expectation fixed with the plan.
The process exiting without an error is not a pass; the records decide. Repair the code so
the session records what was expected. The expectation, the requested conditions, their trial
counts and the response mapping stay as they are. That request names the three actions you
may answer with there (revise, inspect, finish); anywhere else, answer with the files.

{starter}{rules}
Answer with ONE JSON object and nothing else (no Markdown fences, no prose before or after):
{{"files": {{"<relative path>": "<the file's full text>", ...}},
 "note": "<one line: what was wrong and what changed>"}}
Every file is complete UTF-8 text.
"""


def repair_prompt(kind: str, knowledge: str | None = None, *, spec: str | None = None) -> str:
    """The system prompt of a repair after the assembled draft failed its checks."""
    text = _REPAIR.format(
        what="drafted on the `alhazen new` starter" if kind == "new" else "being changed",
        starter=(_STARTER + "\n") if kind == "new" else "",
        rules=_CODE_RULES,
    )
    return text + api_facts() + _REFERENCE + _guide(knowledge, spec)


def manifest_prompt(kind: str, knowledge: str | None = None, *, spec: str | None = None) -> str:
    """The first request's system prompt: ``new`` plans a draft on the starter, ``fork`` a
    change to an existing experiment's files."""
    text = _MANIFEST_NEW if kind == "new" else _MANIFEST_FORK
    return text + _REFERENCE + _guide(knowledge, spec)


def batch_prompt(kind: str, knowledge: str | None = None, *, spec: str | None = None) -> str:
    """The system prompt of every request that writes planned files."""
    text = _BATCH.format(
        what="being drafted on the `alhazen new` starter" if kind == "new" else "being changed",
        starter=(_STARTER + "\n") if kind == "new" else "",
        rules=_CODE_RULES,
    )
    return text + api_facts() + _REFERENCE + _guide(knowledge, spec)


_REFERENCE = "\n\n# Reference: writing an alhazen experiment\n\n"
_SPEC = "\n\n# Spec: implementing an experiment from its description\n\n"
