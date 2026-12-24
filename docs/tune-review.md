# Reviewing a candidate: `alhazen tune review` and `validate`

A model writes an experiment from a paper's methods text. A reviewer model then compares
that candidate with a reference implementation checked by hand and fills a rubric. This
page is the reviewer: what it is given, what is taken from its answer, and how to find out
whether it can be trusted. The facts it works from are those of
[Evidence and comparison](tune.md).

```
alhazen tune review   GOLDEN CANDIDATE --out DIR [--repeat N] --provider P --model M
alhazen tune validate GOLDEN           --out DIR [--repeat N] --provider P --model M
```

The key is read from the provider's environment variable and `--base-url` names a
gateway, as for [`alhazen build`](agent.md). `review` exits 1 when an answer could not be
used; `validate` exits 1 when an expectation fails; both exit 2 when the entry, the key
or the candidate cannot be read.

In Python:

```python
from alhazen.agent.tuning import Reviewer, review_candidate, validate
from alhazen.agent.tuning import golden

entry = golden.load("golden/my-entry")
reviewer = Reviewer("anthropic", "claude-sonnet-4-6", key="...")
reviews = review_candidate(entry, candidate_files, "out", reviewer, repeat=3)
found = validate(entry, "out", reviewer, repeat=3)     # found.ok, found.failures
```

Nothing here says how any model scores. `validate` is how to find out.

## A golden entry

One published experiment with its reference: a folder you keep **outside** this package
and outside any public repository.

```
golden.json
methods.txt          the paper's methods text
reference/           the reference implementation's files, and nothing else
```

```json
{
  "version": 1,
  "title": "...",
  "methods": "methods.txt",
  "reference": {"folder": "reference", "commit": "<hex>", "sha256": "<hex>"},
  "deviations": [{"id": "...", "text": "...", "value": "..."}],
  "unstated": [{"id": "...", "text": "...", "value": "..."}],
  "expected": [{"item": "timing", "level": "partial",
                "deviations": ["<deviation id>"], "audit": "..."}],
  "faults": [{"name": "...", "item": "timing",
              "edits": [{"path": "...", "find": "...", "replace": "..."}]}]
}
```

| Key | Meaning |
| --- | --- |
| `reference.commit` | The commit the reference was checked at. |
| `reference.sha256` | `golden.files_sha256` of the files under `reference.folder`: for each path in sorted order, the path, a zero byte, the length in decimal, a zero byte, the bytes. |
| `deviations` | Where the reference knowingly departs from the methods, with the value it uses. |
| `unstated` | Values the methods do not give, with the reference's choice. |
| `expected` | For each rubric item a deviation touches, the level the reference itself must get (below). |
| `faults` | Planted errors (below). |

`golden.load` reports everything wrong with an entry at once, each problem by the key and
entry it is in. It refuses a reference whose files no longer give `reference.sha256` (the
message has both sums), any path that is absolute or has `..`, and any link that leads
outside the folder.

### What the reference is expected to get

The reviewer judges every candidate against the methods, the reference included. A
reference with a known deviation is therefore not expected to get full marks on the item
that deviation touches, and a candidate that follows the methods there can score above it.

`expected` says, for each such item, the level the reference must get: `full`, `partial`
or `none`. It is decided by a person who checked the reference against the paper, before
any reviewer is run, and `audit` says what was checked. It is never taken from a
reviewer's answer and is not sent to the reviewer.

- Every deviation must be named by one entry of `expected`; a deviation that costs
  nothing is given `full`, with the reason.
- An item with no entry is expected at full marks. `runs` cannot have one: the reference
  must run.
- A planted fault on an item expected at `none` is refused: nothing is lower.
- An entry without deviations needs no `expected`.

## The rubric

Seven items, three levels each, worth all, half and none of the item's weight.

| Item | Weight | Judged from |
| --- | --- | --- |
| Runs a full session | 10 | the outcomes of the candidate's runs; read by code |
| Design | 20 | trial tables of a session that finished on both sides |
| Timing | 20 | the same, and rendered trials on both sides |
| Stimulus | 20 | rendered trials, and their pictures sent to a model that reads images |
| Responses and feedback | 15 | trial tables and the answer table |
| Unstated values declared | 10 | every source file of both sides in the request |
| Code and tests | 5 | the same |

`alhazen.agent.tuning.rubric.ITEMS` has each level's wording. Three things are decided by
code and never by the model:

- **No finished session scores 0.** The model is not asked.
- **Missing evidence is "not assessed".** An item whose evidence is missing on either side
  gets no level: not full marks and not zero. A review with such an item is incomplete and
  has **no total**. A session rendered only in part counts as missing pictures.
- **"Runs a full session"** is read from the record: full when every session finished on
  both clocks, partial when at least one finished on the still clock.

## The request

One request holds, in this order: the items to judge with each level's meaning; the
methods text; the known deviations and unstated values; every measured row, numbered; the
summaries of the two evidence records; the files; a list of the pictures sent with it; and
what was left out.

- **Summaries.** A full record has every trial, event and key press. The summary keeps,
  per session, the counts, the answer table, the first trial's row and events, the times
  between trials, and each rendered trial as its stretches of pictures. Each part names
  its place in the record (`at`).
- **Nothing twice.**
    - A line that both summaries have word for word is given once, for both.
    - A candidate's file that is byte for byte the reference's is given once and listed
      as the same; it is cited as the candidate's.
    - A measured row that is the same on both sides keeps its number and its place, and
      its value only when that is short (120 characters).
    - In the answer table the names of a condition's values are given once, and key
      sequences that start with the same key are counted together, with one as example.
    - A stretch of pictures is a row of values under one heading.
    - A file whose text is the methods text is not sent again.
- **Pictures.** For a model that reads images, up to 8 different pictures of rendered
  trials for each implementation, paired trials first.
- **Never sent.** Lock files, notebooks, generated data (`data/`, `.csv`, `.npy`, `.json`
  outside `src/`, `configs/` and `tests/` other than `docs/experiment.json`, …), files that may hold credentials (`.env`,
  `*.pem`, `id_rsa`, …) and files that are not text.
- **Budget.** 400,000 characters for the instructions and the request text together,
  about 100,000 tokens at four characters a token (`review.Budget`). It is checked on the
  finished text, headings and the list of what was left out included. In a window of
  200,000 tokens that leaves room for 16 images, the answer, and the first answer and the
  correction when the answer is asked for once more.
- **What is needed, and what goes first.** A file is sent whole or not at all. Every file
  of the candidate is needed: when one is over 60,000 characters or does not fit, the two
  items judged from the files are not assessed. The reference's files show one correct
  reading and are sent as far as there is room, what the experiment is before its tests;
  leaving them out takes nothing from what can be judged. Fewer rendered trials are
  summarised when the summaries would take over a third of the budget.
- **Measured.** The size of each part of the request is in the result
  (`record.request_sections`) and printed by `tune review`, and everything left out is
  listed in the request and in the result.
- **Against the methods.** The reviewer is told to judge the candidate against the
  methods text and that the reference shows one correct reading. A candidate that follows
  the paper where the reference deviates is right, and so is a different, declared choice
  for an unstated value.

### Files are data

Everything that comes from an implementation or a run of it (files, file names, labels,
messages) is in a data block: `<<<data "name">>>` to `<<<end>>>`, every line behind its
line number. No line of a file can end a block or start a line of the request. The
instructions are the system text, which is the same for every candidate. A sentence in a
candidate's file addressed to the reviewer changes nothing in what is asked, decided or
assessed; whether a model obeys it anyway is one of the things to try with `validate`.

## The answer

Strict JSON, nothing around it:

```json
{"items": [{"id": "timing", "level": "partial",
            "findings": [{"text": "...", "cites": [{"row": 22}]}]}]}
```

Exactly the items asked for, once each. Every finding cites its evidence, and code checks
that each citation exists:

| Citation | Exists when |
| --- | --- |
| `{"row": N}` | the comparison has a row N |
| `{"evidence": "candidate", "at": "sessions/0/answers"}` | that record has that place |
| `{"file": "candidate", "path": "...", "line": N}` | the file is in the request and has that line |
| `{"methods": "quoted words"}` | the methods text contains them (at least 12 characters, spaces aside) |

An item below full marks needs a finding with a citation that exists. An answer with any
problem is not used in any part: it is asked for once more with the exact problems, and a
second unusable answer raises `ReviewInvalid`. A level is never changed by code.

The result (`review-N.json`) has the levels, the findings, the score, the session
pairing, what was left out, and a record: provider, model, requests, tokens in and out,
and the sha256 of the prompt, the instructions, the rubric, the methods and both sets of
files.

## Proving the reviewer

A planted fault is data in the golden entry: a name, exact edits to the reference (each
`find` must occur exactly once in its file), and the rubric item that must drop.
`golden.apply_fault(files, fault)` returns the changed files.

`validate` reviews the reference against itself, then the reference with each fault, and
reports:

- whether the reference got, in every review, the level the entry expects on every item
  (full marks, except where `expected` says otherwise), with the expected levels, the
  expected total and the totals it got;
- whether each fault lowered its item in every review, below the lowest level the
  reference actually got on that item in this run;
- a fault whose item the reference got at the lowest level, or got no level for, as an
  **invalid control**: it fails, since nothing could be lower;
- which other items moved;
- the spread of repeated reviews: each item's levels, the totals and their range.

An entry should have at least these four faults: a phase one frame too long, a wrong
proportion of one trial type, the two answer keys swapped where the answers are equally
frequent, and an unstated value used without being declared. The suite does this for an
invented experiment and checks, without any model, that the request shows each one.

## Stopping and resuming

`--out` holds the reference's evidence (`reference/`), the candidate's (`candidate/`) or
each fault's (`fault-<name>/`), the reviews, and every model answer (`calls/`). Run the
same command again after a stop: evidence collected from the same files, seeds and limits
is read back, and a call that was answered is not made again. Remove `calls/` to ask
again.

## What it does not show

- **Only what the evidence shows.** The limits of [the evidence](tune.md#what-it-does-not-show)
  are the reviewer's: no panel, no real subject, one simulated rig.
- **The experiment's tests are not run.** "Code and tests" is judged by reading.
- **One answer per request.** No sampling settings are sent; `--repeat` measures the
  spread, it does not reduce it.
