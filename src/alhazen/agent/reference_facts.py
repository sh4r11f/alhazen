"""Live alhazen interfaces carried with batch and repair requests."""

from __future__ import annotations


def api_facts() -> str:
    """Closed alhazen vocabularies generated code must use, read from the code itself so the
    prompt cannot drift from what imports accept."""
    from alhazen.config.sections import SECTIONS

    names = ", ".join(f'"{n}"' for n in SECTIONS)
    return (
        "\n\n# Closed alhazen names (checked before the draft is saved)\n\n"
        f"- `section(name)` accepts only {names}. Any other name raises at import. "
        'Operator keys, response keys and replay settings go under "other"; stream '
        'composition and counts under "session"; item durations under "timing"; what is '
        'drawn under "stimulus".\n'
        "- Every Python file must parse; this is checked before more files are asked for.\n"
        + device_facts()
    )


def device_facts() -> str:
    """How alhazen calls the objects an experiment hands it, read from alhazen's own
    protocols and base classes (the draft's review checks the same signatures)."""
    import inspect

    from alhazen.devices.eyetracker.protocol import EyeTracker
    from alhazen.devices.response import ResponseDevice, ResponseSample
    from alhazen.devices.spikes import SpikeSource
    from alhazen.task.task import Task

    def methods(cls: type) -> str:
        return "; ".join(
            f"`{name}{inspect.signature(fn)}`"
            for name, fn in vars(cls).items()
            if inspect.isfunction(fn) and not name.startswith("_")
        )

    fields = ", ".join(f"{f}" for f in ResponseSample.__dataclass_fields__)
    return (
        "\n# How alhazen calls an experiment's objects (checked before the draft is saved)\n\n"
        "- `alhazen.modes.simulation.Simulation(tracker=, response=, spikes=, task=, describe=)`."
        " Its `response` is a ResponseDevice: "
        + methods(ResponseDevice)
        + f", called once per frame with no arguments, returning `ResponseSample({fields})`"
        " (`from alhazen.devices.response import ResponseSample`; keys are the presses since "
        "the last poll). It is never given the trial context: a scripted subject that must "
        "know what is on screen defines `on_event(self, event)` (subscribed automatically; "
        "`event.name`, `event.t`, `event.trial_index`, `event.payload`) and reacts to the "
        "task's declared events, keeping its own clock for delays.\n"
        "- `tracker` is an EyeTracker: "
        + methods(EyeTracker)
        + ". A task without eye tracking leaves `tracker` out (None); never pass a stand-in "
        "tracker that does not record: alhazen checks `is_recording()` during every trial and "
        "aborts it as a tracker fault when it is False.\n"
        "- `spikes` is a SpikeSource: " + methods(SpikeSource) + ".\n"
        "- A task subclasses `alhazen.Task`; methods it overrides keep these signatures: "
        + methods(Task)
        + ".\n"
    )
