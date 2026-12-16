"""What this alhazen's command line can be asked to record, by name.

The experiment workspace launches each registered experiment with that
experiment's own alhazen, which may be older or newer than the workspace's.
Its interpreter probe (``alhazen.cli.workspace.INTERPRETER_PROBE``) imports
this module, when it exists, and records ``CAPABILITIES`` with the project, so
the workspace sends a flag only to an alhazen that understands it and says,
before a launch, what an older one will not record.

- ``experimenter``: ``--experimenter`` and ``--experimenter-id``, recorded
  in session.json and session.log.
- ``subject-demographics``: ``--age`` and ``--sex``, recorded in
  session.json and session.log (and participants.tsv for a new subject).
- ``duration-estimate``: ``--estimate-duration``, which prints how long the
  launch would take as JSON instead of running it (alhazen.cli.duration).
- ``params-source``: ``--params-source``, the params file as it was chosen
  (the Task parameters entry's file) for a session that runs a copy of it,
  which a task reads with ``alhazen.task.params_source(args)``.
- ``live-streams``: ``--gaze-traces``/``--no-gaze-traces`` and
  ``--eye-camera``/``--no-eye-camera``, how the live monitor's two
  switchable streams start (the rig's ``live_monitor.gaze_traces`` and
  ``.camera`` otherwise).
- ``rig-origin``: ``--rig-origin``, a JSON file saying where the session's
  rig came from (the workspace's machine rig, what the session changed),
  recorded in session.json as ``rig.origin``.
- ``training-mode``: ``--mode training`` with ``--ladder``/``--stage``, a
  stage of a training ladder run.py registers (``LADDERS``), filed under the
  stage's training root (alhazen.training.ladder); test and simulate take
  ``--stage`` to rehearse one.
- ``measure-answers``: ``--measure-answers``, Measure rig's prompts answered on
  the dashboard (alhazen.modes.measure_answers), and a measurement catalog that
  says which inputs are readings taken during the run (``results``), so the
  dashboard offers the others as parameters (``--measure-input``).
- ``session-site``: ``--site-rf-center``, ``--site-rf-size``, ``--site-area``,
  ``--site-note`` (and ``--site-rfmap``, ``--site-last`` for a terminal): the
  session's recording site, recorded in session.json and the snapshot and
  read by the task as ``setup.site`` (alhazen.cli.site).

Names are only ever added. A module without the file is an alhazen from
before any of them.
"""

from __future__ import annotations

CAPABILITIES: frozenset[str] = frozenset(
    {
        "duration-estimate",
        "experimenter",
        "live-streams",
        "measure-answers",
        "params-source",
        "rig-origin",
        "session-site",
        "subject-demographics",
        "training-mode",
    }
)
