"""alhazen's own measurement jobs, the rig's devices for them, and the operator.

Each job here is a thin procedure: it opens what it needs through the run's
:class:`~alhazen.modes.measure_jobs.Devices`, asks the operator for what only
a person can read, and hands the numbers to a tested function
(:mod:`alhazen.modes.measure`, :mod:`alhazen.modes.measure_stats`,
:func:`alhazen.config.gamma.fit_gamma`). Where a claim cannot be measured on
this rig the job says so — *unavailable*, with what would make it available —
rather than reporting a number it did not measure.

The groups, as the dashboard shows them, and what each can and cannot claim
(docs/measure-rig.md has the full metrology notes):

- **Monitor** — refresh and frame timing (measured on the real window);
  viewing distance and size (a tape measure, declared and measured kept
  apart); luminance and gamma (photometer readings in cd/m², fitted, never
  applied); colour (no colorimeter integration: unavailable).
- **Input** — keyboard poll lag and flip-to-key time (human included, and
  said so); mouse pointer travel per centimetre at two speeds (pointer gain
  with any OS acceleration, not sensor DPI).
- **Eye tracker** — calibration (the tracker's own procedure and verdict),
  then accuracy, precision and gain on validation samples taken after it.
- **Reward** — read-only driver/device/channel check; juice per pulse from
  the volume read off a beaker after armed trains, stored as the rig's reward
  calibration per pulse width.
- **Neural** — a bounded read-only look at the configured acquisition: a
  SpikeGLX imec stream's rate, channels and raw noise in ADC counts, or a
  sorted-spike stream's announcements. Never starts, stops or reconfigures it.
"""

from __future__ import annotations

import csv
import logging
import math
import time
from collections.abc import Callable, Mapping
from contextlib import ExitStack
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from alhazen.config.gamma import (
    GREY,
    GUNS,
    THROUGH_CORRECTION,
    THROUGH_IDENTITY,
    VERIFY_TOLERANCE,
    find_gamma,
    fit_guns,
    format_fit,
    gamma_path,
    open_on_identity_ramp,
    read_measurements_by_gun,
)
from alhazen.config.models import RewardHwConfig, RewardPulses, RigConfig, dac_channel_of
from alhazen.config.reward_calibration import record_reward_calibration
from alhazen.display.ruler import draw_ruler_on
from alhazen.display.screen import Screen
from alhazen.errors import RewardError
from alhazen.modes import measure_stats as stats
from alhazen.modes.measure import (
    DEFAULT_ACCURACY_TARGETS_DVA,
    DEFAULT_FLIPS,
    DEFAULT_PRESSES,
    RULER_DVA,
    Measurement,
    calibration_verdict,
    measure_display,
    measure_key_latency,
)
from alhazen.modes.measure_jobs import (
    Devices,
    JobContext,
    JobDuration,
    JobUnavailable,
    MeasurementJob,
    OperatorCancelled,
)
from alhazen.modes.measure_sync import sync_jobs

log = logging.getLogger(__name__)

# Reward volume limits. A calibration collects enough to read well (a few
# mL in a beaker) without ever holding a valve open long enough to flood a
# rig: these bound the plan, all trains together, before anything is armed.
MAX_TRAINS = 50
# A syringe pump's volume is its set rate × the time its gate is held: the
# measurement shows that expectation and compares the beaker reading with it.
# A reading further off than this fraction is flagged and storing it needs a
# second confirmation (the reading is still what gets stored).
EXPECTED_VOLUME_TOLERANCE = 0.20
INTER_TRAIN_S = 1.0
MAX_PULSES = 500
MAX_PULSE_MS = 1000
MAX_TOTAL_OPEN_S = 60.0

# How long the accuracy job samples gaze once the operator says the eye is
# on a target, and its bounds.
DEFAULT_SAMPLE_MS = 500.0
# How long the accuracy job sleeps between looks at the keyboard while a
# target waits for the operator's key and the run's live monitor is being kept
# current (gaze_collector). Far shorter than a person's key press, and long
# enough that the wait does not spin a core.
KEY_POLL_S = 0.005

# The neural stream's listening window, in seconds, and its bounds.
DEFAULT_LISTEN_S = 2.0
NOISE_CHANNELS = 16
NOISE_BLOCK_S = 0.5

STAND_IN_TRACKERS = {"mouse_sim", "scripted"}


# ----------------------------------------------------------------------
# Availability: asked before anything opens
# ----------------------------------------------------------------------


def _needs_window(rig: RigConfig, _inputs: Mapping[str, str]) -> str | None:
    if rig.display.backend == "simulated":
        return "this rig's display is simulated: there is no panel to measure"
    return None


def _needs_real_tracker(rig: RigConfig, inputs: Mapping[str, str]) -> str | None:
    tracker = rig.devices.eyetracker
    if tracker is None:
        return "no eye tracker configured on this rig"
    if tracker.backend in STAND_IN_TRACKERS:
        return (
            f"the rig's tracker is the {tracker.backend} stand-in, which has no calibration, "
            "accuracy or precision to measure"
        )
    return _needs_window(rig, inputs)


def _needs_real_reward(rig: RigConfig, _inputs: Mapping[str, str]) -> str | None:
    reward = rig.devices.reward
    if reward is None:
        return "no reward device configured on this rig"
    if reward.backend == "simulated":
        return "the rig's reward is simulated: it opens no valve and delivers no liquid"
    return None


def _colour_unavailable(_rig: RigConfig, _inputs: Mapping[str, str]) -> str | None:
    return (
        "not supported: alhazen has no colorimeter integration and no colour (xyY) "
        "calibration model. Luminance and gamma are measured by monitor.luminance; a "
        "colour characterisation needs a colorimeter and its own software"
    )


def _neural_unavailable(rig: RigConfig, _inputs: Mapping[str, str]) -> str | None:
    spikes = rig.devices.spikes
    if spikes is None:
        return (
            "no neural acquisition configured: to check a Neuropixels probe, set "
            "devices.spikes with backend: spikeglx (host, port, stream: imec0) — the "
            "SpikeGLX command server, read only. Open Ephys is not supported by alhazen; "
            "a sorted-spike stream is backend: sorted_stream"
        )
    if spikes.backend == "simulated":
        return "the rig's spike source is simulated: there is no acquisition to read"
    return None


# ----------------------------------------------------------------------
# What each job's run time is made of, for the launch estimate
# (JobDuration; alhazen.modes.estimate). Read from the same defaults and
# --measure-input values the jobs read; never opens anything.
# ----------------------------------------------------------------------


def _input_number(inputs: Mapping[str, str], key: str, default: float) -> float:
    """``--measure-input key=value`` as a number, or ``default`` when not given."""
    text = inputs.get(key)
    if text is None or not str(text).strip():
        return default
    value = float(text)
    if not math.isfinite(value) or value <= 0:
        raise ValueError(f"--measure-input {key}={text!r} must be a positive number")
    return value


def _refresh_timed(rig: RigConfig, inputs: Mapping[str, str]) -> float:
    flips = _input_number(inputs, "monitor.refresh.flips", DEFAULT_FLIPS)
    return flips / rig.monitor.refresh_rate_hz


def _neural_timed(_rig: RigConfig, inputs: Mapping[str, str]) -> float:
    return _input_number(inputs, "neural.stream.listen_s", DEFAULT_LISTEN_S)


def _accuracy_timed(_rig: RigConfig, inputs: Mapping[str, str]) -> float:
    window_ms = _input_number(inputs, "tracker.accuracy.window_ms", DEFAULT_SAMPLE_MS)
    return len(DEFAULT_ACCURACY_TARGETS_DVA) * window_ms / 1000.0


def _nothing_timed(_rig: RigConfig, _inputs: Mapping[str, str]) -> float:
    return 0.0


# ----------------------------------------------------------------------
# The jobs
# ----------------------------------------------------------------------


def _refresh(ctx: JobContext) -> Measurement:
    n_flips = (
        int(ctx.number("flips", "flips to time", unit="flips", low=30, high=3600))
        if ctx.input("flips")
        else DEFAULT_FLIPS
    )
    return measure_display(ctx.rig, ctx.devices.get("display"), n_flips, echo=ctx.echo)


def _geometry(ctx: JobContext) -> Measurement:
    monitor = ctx.rig.monitor
    screen = ctx.screen
    bar_px = screen.size2px(RULER_DVA)
    distance = ctx.number(
        "distance_cm",
        "Measure the viewing distance: from the eye (at the chin rest) to the screen centre",
        unit="cm",
        low=10.0,
        high=400.0,
    )
    if ctx.input("bar_cm") is None:
        # The bar waits for a key at the rig, so the dashboard says so too.
        ctx.set_waiting(f"hold a tape to the {RULER_DVA:g}° bar, then press any key")
        try:
            draw_ruler_on(ctx.devices.get("display"), ctx.rig, RULER_DVA)
        finally:
            ctx.set_waiting(None)
    bar_cm = ctx.number(
        "bar_cm",
        f"Length of the {RULER_DVA:g}° bar between its ticks",
        unit="cm",
        low=0.1,
        high=300.0,
    )
    result = stats.geometry_check(
        width_px=monitor.width_px,
        declared_width_cm=monitor.width_cm,
        declared_distance_cm=monitor.distance_cm,
        bar_px=bar_px,
        measured_bar_cm=bar_cm,
        measured_distance_cm=distance,
    )
    error = result["px_per_deg_error"]
    notes = [
        "Declared values are the rig file's; measured ones are the tape's. Nothing here "
        "changes the rig file: if they disagree, edit monitor.width_cm / monitor.distance_cm.",
    ]
    if not result["ok"]:
        notes.append(
            f"Every stimulus size on this rig is off by {100 * error:+.1f}% until the rig file "
            "is corrected."
        )
    return Measurement(
        "viewing geometry",
        f"{result['measured']['px_per_deg']:.2f} px/deg measured against "
        f"{result['declared']['px_per_deg']:.2f} declared ({100 * error:+.1f}%); "
        f"distance {distance:g} cm (declared {monitor.distance_cm:g})",
        bool(result["ok"]),
        {**result, "notes": notes},
    )


_GUN_WORDS = {GREY: "grey", "r": "red", "g": "green", "b": "blue"}


def _set_ramp(display: Any, gamma: Any) -> bool:
    """Put the display on this ramp; False for a stand-in with no ramp to set."""
    setter = getattr(display, "set_gamma", None)
    if setter is None:
        return False
    setter(gamma)
    return True


def _luminance(ctx: JobContext) -> Measurement:
    instrument = (
        ctx.input("instrument")
        or "not named (give --measure-input monitor.luminance.instrument=...)"
    )
    # What the patches are shown through: the identity ramp, which a fit is
    # made from, or the stored correction, which verifies it and is never a fit.
    through = (ctx.input("through") or THROUGH_IDENTITY).strip().lower()
    if through not in (THROUGH_IDENTITY, THROUGH_CORRECTION):
        raise ValueError(
            f"monitor.luminance.through must be {THROUGH_IDENTITY} or {THROUGH_CORRECTION}"
        )
    which = (ctx.input("guns") or GREY).strip().lower()
    if which not in (GREY, "gray", "rgb"):
        raise ValueError("monitor.luminance.guns must be grey or rgb")
    guns = GUNS if which == "rgb" else (GREY,)
    stored = find_gamma(ctx.rig_path, ctx.gamma_beside)
    verifying = through == THROUGH_CORRECTION
    if verifying and stored is None:
        raise ValueError(
            "there is no stored gamma to verify: measure through the identity ramp and apply "
            "that fit first"
        )
    ramp: dict[str, Any] = {"through": through}
    if verifying and stored is not None:
        ramp.update(
            file=stored.path.name, sha256=stored.sha256, exponent=_exponent_list(stored.exponents)
        )
    readings = ctx.input("readings")
    if readings is not None:
        ramps = read_measurements_by_gun(readings)
        source = f"imported from {readings}"
        # Readings made elsewhere: what they were shown through is what the
        # operator says here, or not known.
        ramp["set_by"] = "stated" if ctx.input("through") else "not stated"
        if not ctx.input("through"):
            ramp["through"] = None
    else:
        n_levels = int(ctx.input("levels") or 9)
        if not 3 <= n_levels <= 33:
            raise ValueError("monitor.luminance.levels must be between 3 and 33")
        display = ctx.devices.get("display")
        values = [i / (n_levels - 1) for i in range(n_levels)]
        what = "grey screens" if guns == (GREY,) else "screens of each of red, green and blue"
        # Said once, before the first patch, because a patch is shown with
        # nothing written on it: any text would add its own light to the
        # reading, and a prompt drawn over the patch is what the meter would
        # be pointed at.
        if not ctx.confirm(
            "ready",
            f"Luminance: {n_levels} {what}, darkest to brightest"
            + (", through the stored gamma correction" if verifying else "")
            + ". Each one fills the "
            "screen with nothing written on it. Point the photometer at the middle of the "
            "screen, read it, then press SPACE and type the reading (cd/m²). ESC on a "
            "screen stops the measurement. Is the photometer ready?",
        ):
            raise OperatorCancelled("the operator was not ready to read the photometer")
        hold = patch_holder(display)
        import numpy as np

        # The ramp the patches go through, set here and not assumed: identity
        # for a fit, the stored correction for a verification. Identity again
        # afterwards, which is what measure mode's window opened with.
        target = stored.exponents if verifying and stored is not None else 1.0
        ramp["set_by"] = "measure mode" if _set_ramp(display, target) else "not set"
        ramps = {}
        try:
            for gun in guns:
                measured = []
                word = _GUN_WORDS[gun]
                for index, level in enumerate(values):
                    # The patch stays up, alone, until the operator has the
                    # reading. Only then does the prompt for the number replace it.
                    ctx.set_waiting(
                        f"{word} screen {index + 1} of {n_levels}: read the photometer, "
                        "then press SPACE"
                    )
                    try:
                        if gun == GREY:
                            hold(level)
                        else:
                            hold(level, gun)
                    finally:
                        ctx.set_waiting(None)
                    measured.append(
                        ctx.number(
                            f"level_{index}" if gun == GREY else f"{gun}_level_{index}",
                            f"Photometer reading of the {word} screen just shown, level "
                            f"{level:.3f} ({index + 1} of {n_levels})",
                            unit="cd/m²",
                            low=0.0,
                            high=100000.0,
                        )
                    )
                ramps[gun] = (np.asarray(values), np.asarray(measured))
        finally:
            if verifying:
                _set_ramp(display, 1.0)
        source = "read by the operator from the photometer"
    tables = {
        gun: stats.luminance_summary(list(levels), list(luminances))
        for gun, (levels, luminances) in ramps.items()
    }
    fit = fit_guns(ramps)
    per_gun = "gamma_r" in fit
    # The top-level table is the grey ramp's, as it always was; a per-gun
    # measurement with no grey ramp shows the first gun's there and all of
    # them under ``guns``.
    table = tables[GREY] if GREY in tables and not per_gun else tables[next(iter(tables))]
    ctx.output_dir.mkdir(parents=True, exist_ok=True)
    csv_path = ctx.output_dir / "luminance.csv"
    with csv_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        if set(tables) == {GREY}:
            writer.writerow(["level", "luminance"])
            writer.writerows(zip(table["levels"], table["luminance_cd_m2"], strict=True))
        else:
            writer.writerow(["level", "luminance", "gun"])
            for gun, gun_table in tables.items():
                for level, luminance in zip(
                    gun_table["levels"], gun_table["luminance_cd_m2"], strict=True
                ):
                    writer.writerow([level, luminance, gun])
    stored_fit = dict(stored.fit) if stored is not None else None
    notes = [f"Readings {source}; instrument: {instrument}. Units: cd/m² as entered."]
    if ramp["through"] == THROUGH_CORRECTION:
        notes.append(
            "Shown through the stored correction: this verifies it and cannot be applied as a "
            "gamma. An exponent of 1 means the correction makes luminance linear in level."
        )
    else:
        notes.append(
            "Nothing was applied. To use this fit, run it explicitly: "
            f"alhazen calibrate gamma --rig {ctx.rig_path} --measurements {csv_path} — it "
            f"writes {gamma_path(ctx.rig_path).name}; keep the current file to roll back."
        )
        if ramp["through"] is None:
            notes.append(
                "What these readings were shown through was not stated "
                "(monitor.luminance.through=identity or correction): apply the fit only if "
                "they were made through the identity ramp."
            )
    if stored is not None:
        notes.append(f"The gamma in use now is {format_fit(stored.fit)} ({stored.path.name}).")
    if not all(t["monotonic"] for t in tables.values()):
        notes.append("The readings do not rise with level: check the meter was on the patch.")
    exponents_now = [fit[f"gamma_{gun}"] for gun in GUNS] if per_gun else [fit["gamma"]]
    ok: bool | None = None
    low = min(t["min_cd_m2"] for t in tables.values())
    high = max(t["max_cd_m2"] for t in tables.values())
    if ramp["through"] == THROUGH_CORRECTION:
        worst = max(abs(value - 1.0) for value in exponents_now)
        ok = bool(worst <= VERIFY_TOLERANCE)
        summary = (
            f"through the stored correction: exponent {format_fit(fit)} "
            f"({'within' if ok else 'outside'} {VERIFY_TOLERANCE:g} of 1), "
            f"{low:g}–{high:g} cd/m² over {fit['n_measurements']} readings (verification)"
        )
    else:
        summary = (
            f"gamma {format_fit(fit)}, {low:g}–{high:g} cd/m² over "
            f"{fit['n_measurements']} levels (fitted, not applied)"
        )
    detail: dict[str, Any] = {
        **table,
        "fit": fit,
        "instrument": instrument,
        "source": source,
        "readings_csv": str(csv_path),
        "stored_gamma": stored_fit,
        "ramp": ramp,
        "notes": notes,
    }
    if set(tables) != {GREY}:
        detail["guns"] = tables
    if ramp["through"] == THROUGH_CORRECTION:
        detail["verification"] = {
            "tolerance": VERIFY_TOLERANCE,
            "worst_exponent_error": max(abs(value - 1.0) for value in exponents_now),
            "ok": ok,
        }
    return Measurement("luminance and gamma", summary, ok, detail)


def _exponent_list(values: Any) -> list[float]:
    return [float(values)] * 3 if isinstance(values, (int, float)) else [float(v) for v in values]


_GUN_COLOURS = {"r": (1.0, 0.0, 0.0), "g": (0.0, 1.0, 0.0), "b": (0.0, 0.0, 1.0)}


def show_patch(display: Any, level: float, gun: str = GREY) -> None:
    """Fill the window with one level (0 black, 1 full) of grey, or of one
    gun (``r``, ``g``, ``b``) with the other two off, for a photometer,
    through the window's own colour pipeline."""
    from psychopy import visual

    weights = _GUN_COLOURS.get(gun, (1.0, 1.0, 1.0))
    colour = tuple(2.0 * level * weight - 1.0 for weight in weights)
    rect = visual.Rect(
        display.window,
        width=display.window.size[0],
        height=display.window.size[1],
        units="pix",
        fillColor=colour,
        lineColor=None,
    )
    rect.draw()
    display.flip()


def patch_holder(display: Any) -> Callable[..., None]:
    """A patch shower on the real window: fills it with one level of grey (or
    of the gun named) and keeps it there, with nothing drawn over it, until
    SPACE. ESC raises OperatorCancelled.

    The patch is drawn again on every frame it is held. One draw and one flip
    would leave it up only until the next thing drew — and the next thing
    used to be the prompt for the reading, so the operator never saw a patch
    to point the meter at.
    """
    from psychopy import event

    def hold(level: float, gun: str = GREY) -> None:
        event.clearEvents()
        while True:
            if gun == GREY:
                show_patch(display, level)
            else:
                show_patch(display, level, gun)
            pressed = event.getKeys(keyList=["space", "escape"])
            if "escape" in pressed:
                raise OperatorCancelled("the operator stopped the luminance readings")
            if "space" in pressed:
                return

    return hold


def _keys(ctx: JobContext) -> Measurement:
    from alhazen.modes.measure import _psychopy_key_waiter

    display = ctx.devices.get("display")
    presses = int(ctx.input("presses") or DEFAULT_PRESSES)
    if not 3 <= presses <= 200:
        raise ValueError("input.keys.presses must be between 3 and 200")
    ctx.set_waiting(f"press any key, {presses} times, when asked")
    try:
        return measure_key_latency(
            display, _psychopy_key_waiter(), presses, show=display.show_message
        )
    finally:
        ctx.set_waiting(None)


def _mouse(ctx: JobContext) -> Measurement:
    distance = ctx.number(
        "distance_cm",
        "How far you will slide the mouse on the desk each pass, measured with a real ruler "
        "laid beside it (nothing is drawn on the screen for this)",
        unit="cm",
        low=1.0,
        high=50.0,
    )
    passes = int(ctx.input("passes") or 3)
    drag = mouse_dragger(ctx.devices.get("display"))
    slow: list[float] = []
    fast: list[float] = []
    for speed, bucket in (("slowly", slow), ("quickly", fast)):
        for index in range(passes):
            ctx.set_waiting(f"slide the mouse {distance:g} cm {speed} ({index + 1} of {passes})")
            try:
                bucket.append(
                    drag(
                        f"Lay a real ruler on the desk beside the mouse. Hold the left "
                        f"button, slide the mouse {distance:g} cm {speed} along it, left to "
                        f"right, then release. The screen shows no ruler: the distance is "
                        f"measured on the desk. ({index + 1} of {passes}; ESC stops)"
                    )
                )
            finally:
                ctx.set_waiting(None)
    result = stats.pointer_gain(slow, fast, distance)
    notes = [
        "This is pointer travel per centimetre: the sensor's resolution times the operating "
        "system's pointer gain and acceleration. It is not the sensor's DPI, which needs the "
        "device's raw counts.",
    ]
    if result["acceleration_suspected"]:
        notes.append(
            f"Fast passes moved {result['fast_over_slow']:.2f}× as far as slow ones: pointer "
            "acceleration is on, so a mouse response's pixel distance depends on its speed."
        )
    return Measurement(
        "mouse pointer gain",
        f"{result['slow']['mean_px_per_cm']:.1f} px/cm slow, "
        f"{result['fast']['mean_px_per_cm']:.1f} px/cm fast (×{result['fast_over_slow']:.2f})",
        None,
        {**result, "slow_px": slow, "fast_px": fast, "notes": notes},
    )


def mouse_dragger(display: Any) -> Callable[[str], float]:
    """A drag reader on the real window: shows the prompt, waits for the
    left button to go down and come up, returns the pointer's horizontal
    travel in px. ESC raises OperatorCancelled."""
    from psychopy import event

    mouse = event.Mouse(win=display.window)

    def drag(prompt: str) -> float:
        display.show_message(prompt)
        event.clearEvents()
        while not mouse.getPressed()[0]:
            if "escape" in event.getKeys(keyList=["escape"]):
                raise OperatorCancelled("the operator stopped the mouse passes")
            time.sleep(0.002)
        start = mouse.getPos()
        while mouse.getPressed()[0]:
            time.sleep(0.002)
        end = mouse.getPos()
        return float(abs(end[0] - start[0]))

    return drag


def _datapixx_connection(cfg: RewardHwConfig) -> Measurement:
    """Like the NI-DAQ check, it changes no output: the DATAPixx3 is opened,
    what decides the gate's safety (digital-output modes for a DOUT gate; DAC
    settings and the TRACKPixx3 analog-output mode for a DAC gate) and the
    gate's register are read, and it is released. No output value is
    written, not even the rest level;
    reading the registers takes one register-cache round trip
    (DPxUpdateRegCache writes libdpx's cache back to the device, then
    reads), the only refresh pypixxlib offers."""
    from alhazen.devices.reward import probe_datapixx_gate

    detail: dict[str, Any] = {
        "backend": cfg.backend,
        "line": cfg.line,
        "polarity": cfg.polarity,
        "pump": cfg.pump.model_dump() if cfg.pump is not None else None,
        "notes": [
            "No output value was written, not even the gate's rest level. Reading the "
            "registers took one register-cache round trip (DPxUpdateRegCache writes libdpx's "
            "cache back, then reads). Register values are what libdpx reads back, not "
            "voltages on the pins.",
            "Whether the pump runs, and how much it delivers, is reward.volume's question.",
        ],
    }
    try:
        state = probe_datapixx_gate(cfg)
    except RewardError as error:
        return Measurement("reward connection", str(error), False, {**detail, "error": str(error)})
    detail["state"] = state
    refusal = state["refusal"]
    if refusal is not None:
        return Measurement(
            "reward connection",
            f"{cfg.line} answers, but a gate would be refused: {refusal}",
            False,
            detail,
        )
    return Measurement(
        "reward connection",
        f"{cfg.line} answers; gate register reads {state['gate_level_before']} "
        f"({cfg.polarity}: rests {'HIGH' if cfg.polarity == 'active_low' else 'LOW'})",
        True,
        detail,
    )


def _reward_connection(ctx: JobContext) -> Measurement:
    cfg = ctx.rig.devices.reward
    assert cfg is not None  # unavailable() refused a rig without one
    if cfg.backend == "datapixx":
        return _datapixx_connection(cfg)
    try:
        import nidaqmx.system
    except ImportError as error:
        return Measurement(
            "reward connection",
            "the NI-DAQmx Python package is not installed: this rig cannot open its valve",
            False,
            {
                "backend": cfg.backend,
                "error": str(error),
                "notes": ["Install alhazen's [nidaq] extra and NI-DAQmx on the rig."],
            },
        )
    system = nidaqmx.system.System.local()
    try:
        version = system.driver_version
        driver = f"{version.major_version}.{version.minor_version}.{version.update_version}"
        devices = {device.name: device for device in system.devices}
    except Exception as error:  # the driver library itself is what is being checked
        return Measurement(
            "reward connection",
            f"the NI-DAQmx driver did not answer: {type(error).__name__}: {error}",
            False,
            {"backend": cfg.backend, "error": str(error)},
        )
    channel = f"{cfg.device}/{cfg.channel}"
    found = cfg.device in devices
    if cfg.digital:
        return _nidaq_digital_connection(cfg, driver, devices)
    channels = list(devices[cfg.device].ao_physical_chans.channel_names) if found else []
    ok = found and channel in channels
    detail = {
        "backend": cfg.backend,
        "driver": driver,
        "devices": sorted(devices),
        "device": cfg.device,
        "product": getattr(devices.get(cfg.device), "product_type", None),
        "channel": channel,
        "ao_channels": channels,
        "voltage": cfg.voltage,
        "notes": [
            "Read only: no task was created and no line was written. Whether the valve "
            "opens, and how much it delivers, is reward.volume's question."
        ],
    }
    if not found:
        listed = ", ".join(sorted(devices)) or "none"
        summary = f"{cfg.device} is not among the devices the driver lists ({listed})"
    elif not ok:
        summary = f"{cfg.device} has no analog output {cfg.channel}"
    else:
        summary = f"NI-DAQmx {driver}: {channel} present on {detail['product'] or cfg.device}"
    return Measurement("reward connection", summary, ok, detail)


def _nidaq_digital_connection(cfg: RewardHwConfig, driver: str, devices: Any) -> Measurement:
    """The same read-only question for an NI-DAQ digital reward line: is the
    line among the device's digital-output lines. No task, no write."""
    found = cfg.device in devices
    lines = list(devices[cfg.device].do_lines.channel_names) if found else []
    ok = found and cfg.line.lower() in {name.lower() for name in lines}
    detail = {
        "backend": cfg.backend,
        "output": cfg.output,
        "driver": driver,
        "devices": sorted(devices),
        "device": cfg.device,
        "product": getattr(devices.get(cfg.device), "product_type", None),
        "channel": cfg.line,
        "do_lines": lines,
        "active_level": cfg.active_level,
        "notes": [
            "Read only: no task was created and no line was written, so the line's level "
            "is whatever it was. Whether the pump runs at the active level, and how much it "
            "delivers, is reward.volume's question."
        ],
    }
    if not found:
        listed = ", ".join(sorted(devices)) or "none"
        summary = f"{cfg.device} is not among the devices the driver lists ({listed})"
    elif not ok:
        summary = f"{cfg.device} has no digital output line {cfg.channel}"
    else:
        summary = (
            f"NI-DAQmx {driver}: {cfg.line} present on {detail['product'] or cfg.device} "
            f"(digital, active {cfg.active_level})"
        )
    return Measurement("reward connection", summary, ok, detail)


def _delivery_report(dispenser: Any, pulses: RewardPulses, error: str | None) -> dict[str, Any]:
    """One delivery of the bench run, for the saved report: what was asked
    for, and what the backend says it played (its trace's ``output``, or its
    own ``last_output``): what timed it, the pulses in it and their widths
    and gaps. None of it is a measurement of the pump."""
    from alhazen.devices.reward import reward_trace

    trace = reward_trace(dispenser)
    played: Any = None
    if trace is not None:
        played = trace.timing.get("output")
    if played is None:
        played = getattr(dispenser, "last_output", None)
    played = dict(played) if isinstance(played, Mapping) else {}
    return {
        "commanded": {
            "n_pulses": pulses.n_pulses,
            "pulse_ms": pulses.pulse_ms,
            "inter_pulse_ms": pulses.inter_pulse_ms,
        },
        "completed": error is None,
        "error": error,
        "request_id": trace.request_id if trace is not None else None,
        "timing": played.get("timing"),
        "n_pulses": played.get("n_pulses"),
        "pulse_ms": played.get("pulse_ms"),
        "gap_ms": played.get("gap_ms"),
        "edges": played.get("pulses"),
        "final_level": played.get("final_level"),
    }


def _final_level(dispenser: Any, deliveries: list[dict[str, Any]]) -> str:
    """The level the line was last commanded to, as the backend reports it;
    said to be unreported when it reports none. Commanded, never measured."""
    level = getattr(dispenser, "final_level", None)
    if not isinstance(level, str) and deliveries:
        level = deliveries[-1].get("final_level")
    return level if isinstance(level, str) else "not reported by this backend"


def _reward_volume(ctx: JobContext) -> Measurement:
    """Juice per pulse: armed trains into a beaker, the volume read off it.

    The operator chooses how many trains, the pulses in each, the pulse
    width and the gap; the line and voltage are the rig's. Nothing moves
    until they arm it at the rig; the trains then run once, in a row, and a
    failure part-way stops the run and is never retried (a second attempt
    into the same beaker would make the reading wrong). The volume per pulse
    is the volume the operator READ, over the pulses delivered: no volume is
    claimed without that reading. A measured result is stored as the rig's
    reward calibration for that pulse width (config/reward_calibration.py),
    which sessions use to turn a reward given in µL into pulses.
    """
    hardware = ctx.rig.devices.reward
    assert hardware is not None  # unavailable otherwise (_needs_real_reward)
    trains = int(
        ctx.number("trains", "How many trains to deliver", unit="trains", low=1, high=MAX_TRAINS)
    )
    n_pulses = int(
        ctx.number("pulses", "Pulses in each train", unit="pulses", low=1, high=MAX_PULSES)
    )
    if hardware.digital and hardware.pulse_ms is not None and hardware.inter_pulse_ms is not None:
        # An NI-DAQ digital line's pulse is the rig's own, not a choice made
        # at the bench: the line refuses any other (NidaqDigitalReward).
        pulse_ms, gap_ms = hardware.pulse_ms, hardware.inter_pulse_ms
        if pulse_ms > MAX_PULSE_MS:
            raise ValueError(
                f"the rig's reward pulse_ms is {pulse_ms} ms; the limit here is {MAX_PULSE_MS} ms"
            )
    else:
        pulse_ms = int(ctx.number("pulse_ms", "Pulse width", unit="ms", low=1, high=MAX_PULSE_MS))
        # 0 is a continuous train: its own measurement, never borrowed from
        # separated pulses (config/reward_calibration.py spacing_refusal).
        gap_ms = int(
            ctx.number("inter_pulse_ms", "Gap between pulses", unit="ms", low=0, high=5000)
        )
    total_pulses = trains * n_pulses
    open_s = total_pulses * pulse_ms / 1000.0
    if total_pulses > MAX_PULSES:
        raise ValueError(
            f"{trains} trains × {n_pulses} pulses is {total_pulses} pulses; the limit is "
            f"{MAX_PULSES} — use fewer trains or pulses"
        )
    if open_s > MAX_TOTAL_OPEN_S:
        raise ValueError(
            f"{total_pulses} × {pulse_ms} ms holds the line open {open_s:g} s in total; the "
            f"limit is {MAX_TOTAL_OPEN_S:g} s — use fewer or shorter pulses"
        )
    pulses = RewardPulses(n_pulses=n_pulses, pulse_ms=pulse_ms, inter_pulse_ms=gap_ms)
    line = hardware.line
    # A DATAPixx3 gate: the pump's own settings decide the volume, so the arm
    # prompt states them and the calibration records them (gate_identity).
    gate_identity: dict[str, Any] = (
        hardware.calibration_identity() if hardware.gated or hardware.digital else {}
    )
    level = (
        f" at {hardware.voltage:g} V / 0 V" if dac_channel_of(hardware.channel) is not None else ""
    )
    where = (
        f"{line} ({hardware.polarity} gate{level}; pump {hardware.pump.model}, "
        f"{hardware.pump.rate_ul_per_min:g} µL/min, {hardware.pump.syringe_diameter_mm:g} mm "
        f"syringe — as set on the pump)"
        if hardware.pump is not None
        else f"{line} (digital, active {hardware.active_level}, rearm {hardware.rearm_ms} ms)"
        if hardware.digital
        else f"{line} at {hardware.voltage:g} V"
    )
    train_s = n_pulses * (pulse_ms + gap_ms) / 1000.0
    # A pump dispenses at its set rate while the gate is held, so the plan has
    # an expected volume; a valve (NI-DAQ solenoid) has none worth stating.
    expected_ul = (
        hardware.pump.rate_ul_per_min / 60.0 * open_s if hardware.pump is not None else None
    )
    plan = {
        "trains": trains,
        "pulses_per_train": n_pulses,
        "n_pulses": total_pulses,
        "pulse_ms": pulse_ms,
        "inter_pulse_ms": gap_ms,
        "inter_train_s": INTER_TRAIN_S,
        "line": line,
        "voltage": hardware.voltage,
        **gate_identity,
        "total_open_s": open_s,
        "run_s": trains * train_s + (trains - 1) * INTER_TRAIN_S,
    }
    if expected_ul is not None:
        plan["expected_ul"] = round(expected_ul, 1)
    thing = "PUMP" if hardware.pump is not None else "VALVE"
    held = "gate held" if hardware.pump is not None else "valve open"
    expect = (
        f" At the pump's set rate that should be about {expected_ul:.0f} µL "
        f"({expected_ul / 1000.0:.3g} mL)."
        if expected_ul is not None
        else ""
    )
    armed = ctx.confirm(
        "arm",
        f"ARM THE {thing}? {trains} train(s) of {n_pulses} pulses × {pulse_ms} ms on {where} "
        f"({held} {open_s:g} s in total, about {plan['run_s']:.0f} s).{expect} "
        "An empty beaker must be under the spout. Yes delivers once; no cancels.",
    )
    if not armed:
        raise OperatorCancelled("not armed: no pulse was sent")
    dispenser = ctx.devices.get("reward")
    started = time.perf_counter()
    delivered = 0
    # The run's own record, saved with the report whether it finishes or
    # not: asked for, handed to the device, and returned without error.
    deliveries: list[dict[str, Any]] = []
    for index in range(trains):
        if index:
            time.sleep(INTER_TRAIN_S)
        try:
            dispenser.deliver(pulses)
        except Exception as error:
            deliveries.append(
                _delivery_report(dispenser, pulses, f"{type(error).__name__}: {error}")
            )
            # Uncertain: some pulses of this train may have run. Never
            # retried, and no volume is asked for or recorded.
            return Measurement(
                "reward volume",
                f"train {index + 1} of {trains} did not complete ({type(error).__name__}: "
                f"{error}); stopped, NOT retried, nothing recorded — empty the beaker before "
                "measuring again",
                False,
                {
                    "plan": plan,
                    "delivered": "uncertain",
                    "trains_completed": delivered,
                    "error": str(error),
                    "counts": {
                        "requested": trains,
                        "started": len(deliveries),
                        "completed": delivered,
                    },
                    "deliveries": deliveries,
                    "final_level": _final_level(dispenser, deliveries),
                    "volume_ml": None,
                },
            )
        deliveries.append(_delivery_report(dispenser, pulses, None))
        delivered += 1
    commanded_s = time.perf_counter() - started
    volume_ml = ctx.number(
        "volume_ml", "Volume collected, read off the beaker", unit="mL", low=0.001, high=1000.0
    )
    result = stats.reward_volume_read(volume_ml=volume_ml, n_pulses=total_pulses, pulse_ms=pulse_ms)
    notes = [
        "The volume is the operator's reading of the beaker, not the command: a returned "
        "command proves the trains were played out, not that liquid flowed.",
        "Valid for this pulse width on this line at this voltage only; another width is "
        "a separate measurement (the valve is not linear near its opening time)."
        if hardware.pump is None
        else "Valid for this pulse width on this line with these pump settings only; another "
        "width is a separate measurement (motor start-up and syringe compliance weigh more "
        "in short pulses).",
    ]
    comparison: dict[str, Any] | None = None
    if expected_ul is not None:
        comparison = stats.reward_volume_vs_expected(
            read_ul=result["volume_ul"],
            expected_ul=expected_ul,
            tolerance=EXPECTED_VOLUME_TOLERANCE,
        )
        if comparison["within_tolerance"]:
            notes.append(
                f"The reading ({result['volume_ul']:.0f} µL) is {comparison['percent']:.0f}% of "
                f"what the pump's set rate gives for this gate time ({expected_ul:.0f} µL)."
            )
        else:
            notes.append(
                f"CHECK: the reading ({result['volume_ul']:.0f} µL) is "
                f"{comparison['percent']:.0f}% of what the pump's set rate gives for this gate "
                f"time ({expected_ul:.0f} µL), more than "
                f"{EXPECTED_VOLUME_TOLERANCE * 100:.0f}% off. Likely causes: the rate or syringe "
                "diameter set on the pump differs from the rig file; the pump stopped at its "
                "target volume; motor start-up lag or syringe compliance eats short pulses; "
                "air in the line; a misread beaker."
            )
    stored: str | None = None
    keep = True
    if (
        comparison is not None
        and not comparison["within_tolerance"]
        and not _inside_alhazen(ctx.rig_path)
    ):
        keep = ctx.confirm(
            "store_off_expected",
            f"The reading is {comparison['percent']:.0f}% of the expected "
            f"{expected_ul:.0f} µL. Store it as the rig's calibration anyway? Yes stores "
            "the reading; no keeps it in this report only.",
        )
    if _inside_alhazen(ctx.rig_path):
        notes.append(
            "Not stored as the rig's calibration: the rig file is one of alhazen's shared rigs. "
            "Measure on the experiment's own rig file to store it."
        )
    elif not keep:
        notes.append(
            "Not stored as the rig's calibration: the operator declined after the reading "
            "differed from the expected volume."
        )
    else:
        stored = str(
            record_reward_calibration(
                ctx.rig_path,
                {
                    "pulse_ms": pulse_ms,
                    "ul_per_pulse": round(result["ul_per_pulse"], 3),
                    "line": line,
                    "voltage": hardware.voltage,
                    **gate_identity,
                    "measured_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    "trains": trains,
                    "pulses_per_train": n_pulses,
                    "inter_pulse_ms": gap_ms,
                    "volume_ml": volume_ml,
                    **(
                        {
                            "expected_ul": round(comparison["expected_ul"], 1),
                            "read_vs_expected": round(comparison["ratio"], 3),
                        }
                        if comparison is not None
                        else {}
                    ),
                },
            )
        )
        notes.append(f"Stored as the rig's reward calibration for {pulse_ms} ms pulses: {stored}.")
    summary = (
        f"{result['ul_per_pulse']:.1f} µL per {pulse_ms} ms pulse "
        f"({result['volume_ul']:.0f} µL over {total_pulses} pulses in {trains} train(s))"
    )
    if comparison is not None:
        summary += (
            f"; expected about {comparison['expected_ul']:.0f} µL from the pump's set rate "
            f"({comparison['percent']:.0f}%)"
        )
        if not comparison["within_tolerance"]:
            summary = "CHECK: " + summary
    return Measurement(
        "reward volume",
        summary,
        None,
        {
            **result,
            "expected": comparison,
            "plan": plan,
            "delivered": f"{delivered} train(s), commanded once each",
            "counts": {"requested": trains, "started": len(deliveries), "completed": delivered},
            "deliveries": deliveries,
            "final_level": _final_level(dispenser, deliveries),
            "volume_ml": volume_ml,
            "command_returned_after_s": round(commanded_s, 3),
            "calibration_file": stored,
            "notes": notes,
        },
    )


def _inside_alhazen(rig_path: str) -> bool:
    """Whether the rig file is one of alhazen's own shared rigs, which a
    measurement must never write beside (it lives in the installed package)."""
    import alhazen

    package = Path(alhazen.__file__).resolve().parent
    try:
        Path(rig_path).resolve().relative_to(package)
    except ValueError:
        return False
    return True


# Photon timing: how many times the patch flashes, and the black frames
# between two flashes (far enough apart that a diode edge has one TTL near it).
DEFAULT_PHOTON_FLASHES = 60
PHOTON_GAP_FRAMES = 15
PHOTON_NOT_MEASURED = (
    "photon timing NOT measured: that needs the photodiode and the trigger recorded on one "
    "stream. Record the NI stream in SpikeGLX while this runs, then run it again with "
    "recording=<run folder> diode_channel=<analog channel> ttl_bit=<digital bit>"
)


def _photon_unavailable(rig: RigConfig, inputs: Mapping[str, str]) -> str | None:
    if inputs.get("monitor.photon.recording"):
        return None  # reading a recording opens no window
    if rig.display.photodiode is None:
        return (
            "no display.photodiode on this rig: set its corner and size so there is a patch "
            "to flash under the diode"
        )
    return _needs_window(rig, inputs)


def _photon_timed(rig: RigConfig, inputs: Mapping[str, str]) -> float:
    if inputs.get("monitor.photon.recording"):
        return 0.0
    flashes = _input_number(inputs, "monitor.photon.flashes", DEFAULT_PHOTON_FLASHES)
    return flashes * (1 + PHOTON_GAP_FRAMES) / rig.monitor.refresh_rate_hz


def _photon(ctx: JobContext) -> Measurement:
    recording = ctx.input("recording")
    if recording:
        return _photon_from_recording(ctx, recording)
    return flash_patch(
        ctx.rig,
        ctx.devices.get("display"),
        ctx.devices.get("sync") if ctx.rig.devices.sync is not None else None,
        int(ctx.input("flashes") or DEFAULT_PHOTON_FLASHES),
    )


def flash_patch(
    rig: RigConfig, display: Any, sync: Any, flashes: int, patch: Any = None
) -> Measurement:
    """Flash the photodiode patch ``flashes`` times, each with the rig's
    trigger, for a recording to be read afterwards. Measures nothing itself:
    the screen and the lines are outputs, and nothing here reads them back.
    """
    from alhazen.stimuli.photodiode import make_photodiode

    if not 5 <= flashes <= 2000:
        raise ValueError("monitor.photon.flashes must be between 5 and 2000")
    assert rig.display.photodiode is not None
    if patch is None:
        patch = make_photodiode(display, Screen.from_monitor(rig.monitor), rig.display.photodiode)
    sync_cfg = rig.devices.sync
    trigger = sync_cfg.visual_trigger if sync_cfg is not None else None
    word = line = None
    if sync is not None and trigger is not None:
        # Every event bit, no trial bits: one edge per flash on each line.
        word = trigger.word(trigger.event_bits, 0)
        ttl = f"word {word:#x} latched on the video sync of the flash's flip"
    elif sync is not None and sync_cfg is not None and sync_cfg.event_lines:
        line = sorted(set(sync_cfg.event_lines.values()))[0]
        ttl = f"software pulse on {line} after flip() returned (as a session marks events)"
    else:
        ttl = "no trigger: the rig has no sync lines"
    for _ in range(flashes):
        patch.draw(patch.armed_events or ("flash",), force=True)
        if word is not None:
            sync.schedule_word(word)
        display.flip()
        if line is not None:
            sync.pulse(line)
        for gap in range(PHOTON_GAP_FRAMES):
            patch.draw(())
            if word is not None and gap == 0:
                sync.schedule_word(0)
            display.flip()
    return Measurement(
        "photon timing",
        f"patch flashed {flashes} times; trigger: {ttl}. {PHOTON_NOT_MEASURED}",
        None,
        {"flashes": flashes, "trigger": ttl, "word": word, "line": line, "measured": False},
    )


def _photon_from_recording(ctx: JobContext, recording: str) -> Measurement:
    from alhazen.analysis.photodiode import photon_timing_from_recording

    channel, bit, bound = ctx.input("diode_channel"), ctx.input("ttl_bit"), ctx.input("max_abs_ms")
    if channel is None or bit is None:
        raise ValueError(
            "monitor.photon.recording needs diode_channel (the NI analog channel the diode is "
            "on) and ttl_bit (the NI digital bit the trigger is on): neither is guessed"
        )
    pairing = photon_timing_from_recording(
        recording,
        diode_channel=int(channel),
        ttl_bit=int(bit),
        max_abs_ms=float(bound) if bound else 50.0,
    )
    detail = {**pairing.to_dict(), "measured": pairing.n_matched > 0}
    detail["diode_channel"], detail["ttl_bit"] = int(channel), int(bit)
    detail["notes"] = [
        "Diode minus TTL, both edges from the NI stream: positive when light followed the "
        "trigger. It holds the panel's response and the patch's place in the scan-out.",
        "Nothing here reads the tracker's message or the session's own timestamps.",
    ]
    if not pairing.n_matched:
        return Measurement(
            "photon timing",
            f"not measured: none of {pairing.n_ttl} TTL edges has one of {pairing.n_diode} "
            f"diode edges within {pairing.max_abs_ms:g} ms",
            False,
            detail,
        )
    d = detail
    clean = not (pairing.unmatched_ttl or pairing.unmatched_diode or pairing.ambiguous)
    return Measurement(
        "photon timing",
        f"diode minus TTL: median {d['median_ms']:+.3f} ms, MAD {d['mad_ms']:.3f} ms, range "
        f"{d['min_ms']:+.3f} to {d['max_ms']:+.3f} ms over {pairing.n_matched} flashes"
        + (
            ""
            if clean
            else f"; {pairing.unmatched_ttl} TTL and {pairing.unmatched_diode} diode edges "
            f"unmatched, {pairing.ambiguous} pairs ambiguous"
        ),
        # A lag is a fact about the rig; edges that do not pair one to one
        # mean the two signals are not the same flashes.
        None if clean else False,
        detail,
    )


def _neural(ctx: JobContext) -> Measurement:
    cfg = ctx.rig.devices.spikes
    assert cfg is not None
    if cfg.backend == "sorted_stream":
        from alhazen.session.checks import check_spikes

        result = check_spikes(ctx.rig)
        return Measurement(
            "neural stream",
            f"sorted-spike stream: {result.detail}",
            result.ok,
            {
                **result.evidence,
                "stream_type": "sorted units over ZeroMQ (not raw IMEC samples)",
                "notes": [
                    "A sorted stream carries unit spike times, not raw AP/LF samples: "
                    "no sample rate, channel noise or gain can be read from it."
                ],
            },
        )
    listen_s = float(ctx.input("listen_s") or DEFAULT_LISTEN_S)
    if not 0.5 <= listen_s <= 10.0:
        raise ValueError("neural.stream.listen_s must be between 0.5 and 10")
    from alhazen.devices.spikes import parse_stream

    js, ip = parse_stream(cfg.stream)
    connection = ctx.devices.get("spikes")
    version = connection.version()
    if not connection.is_running():
        raise JobUnavailable(
            f"SpikeGLX at {cfg.host}:{cfg.port} answers (version {version}) but no acquisition "
            "is running; this check reads a running stream and never starts one"
        )
    rate = connection.sample_rate(js, ip)
    counts = connection.acq_channel_counts(js, ip)
    first, t0 = connection.sample_count(js, ip), time.monotonic()
    time.sleep(listen_s)
    last, t1 = connection.sample_count(js, ip), time.monotonic()
    flow = stats.stream_rate(first, last, t1 - t0, rate)
    detail: dict[str, Any] = {
        "software": f"SpikeGLX {version}",
        "stream": cfg.stream,
        "stream_type": "imec (raw AP/LF/SY)" if cfg.stream.startswith("imec") else cfg.stream,
        "channel_counts": counts,
        "channel_kinds": ["AP", "LF", "SY"] if cfg.stream.startswith("imec") else None,
        **flow,
    }
    noise = None
    n_neural = counts[0] if counts else 0
    if flow["advancing"] and n_neural:
        channels = list(range(min(NOISE_CHANNELS, n_neural)))
        want = max(2, int(rate * NOISE_BLOCK_S))
        head, block = connection.fetch(js, ip, max(0, last - want), want, channels)
        noise = stats.channel_noise(block)
        detail["noise"] = {**noise, "channels": channels, "first_sample": head}
    ok = flow["advancing"] and abs(flow["rate_error"]) <= 0.02
    detail["notes"] = [
        "Read only: the acquisition was not started, stopped or reconfigured; nothing was "
        "written or uploaded.",
        "Noise is RMS in int16 ADC counts: converting to µV needs the probe's gain, which "
        "this check does not read.",
    ]
    noise_line = (
        f", median RMS {noise['rms_counts_median']:.1f} counts on {noise['n_channels']} AP channels"
        if noise
        else ""
    )
    return Measurement(
        "neural stream",
        f"{cfg.stream} at {flow['observed_hz']:.0f} Hz observed / {rate:g} reported, "
        f"channels {counts}{noise_line}",
        ok,
        detail,
    )


def _tracker_calibration(ctx: JobContext) -> Measurement:
    tracker = ctx.devices.get("tracker")
    if ctx.live is None:
        result = tracker.calibrate()
    else:
        # The same one calibrate() call, with the run's live monitor
        # following it: the camera image, each stage of the walk and the
        # fitted points when it ends (measure_live.MeasureLiveView.calibrate).
        result = ctx.live.calibrate(tracker, ctx.devices.get("display"))
    proceed, line = calibration_verdict(result)
    detail: dict[str, Any] = {"calibration": line}
    if result is not None:
        detail.update(
            layout=result.layout,
            n_targets=result.n_targets,
            eye=result.eye,
            # Whose left and right the eye and the targets' errors name
            # (a TRACKPixx3: "subject" or "camera"), and the camera eye read.
            eye_naming=result.eye_naming,
            camera_eye=result.camera_eye,
            advance=result.advance,
            aborted=result.aborted,
            note=result.note,
            target_style=result.target_style,
            targets=[
                {
                    "target_px": list(t.target_px),
                    "left_error_deg": t.left_error_deg,
                    "right_error_deg": t.right_error_deg,
                }
                for t in result.targets
            ],
        )
    if result is not None and result.aborted:
        raise OperatorCancelled(f"calibration aborted: {line}")
    ok = None if result is None or result.ok is None else bool(result.ok and proceed)
    return Measurement("eye tracker calibration", line, ok, detail)


def _tracker_accuracy(ctx: JobContext) -> Measurement:
    tracker = ctx.devices.get("tracker")
    display = ctx.devices.get("display")
    window_ms = float(ctx.input("window_ms") or DEFAULT_SAMPLE_MS)
    if not 100.0 <= window_ms <= 3000.0:
        raise ValueError("tracker.accuracy.window_ms must be between 100 and 3000")
    screen = ctx.screen
    targets = [(screen.deg2px(x), screen.deg2px(y)) for x, y in DEFAULT_ACCURACY_TARGETS_DVA]
    idle = None
    if ctx.live is not None:
        # The camera stays on the run's live monitor while each target waits
        # for the operator's key: that wait is when somebody checks the eye
        # is still in the image. Nothing is read from the camera during the
        # sampling window itself.
        ctx.live.watch(tracker, display)
        idle = ctx.live.idle
    collect = gaze_collector(tracker, display, screen, idle)
    samples = []
    tracker.start_trial(0, "accuracy check")
    try:
        for index, position in enumerate(targets):
            ctx.set_waiting(
                f"subject on target {index + 1} of {len(targets)}: press a key when steady"
            )
            try:
                samples.append(collect(position, window_ms / 1000.0, ctx.echo))
            finally:
                ctx.set_waiting(None)
    finally:
        tracker.stop_trial()
    quality = stats.gaze_quality(targets, samples, screen)
    if ctx.live is not None:
        # The page's Validation panel: the targets, the mean gaze on each and
        # the errors, from the numbers just computed.
        ctx.live.show_accuracy(targets, quality, window_ms=window_ms)
    calibration = ctx.results.get("tracker.calibration")
    ok = quality["accuracy_max_dva"] <= 1.0
    gain = quality["gain"]
    return Measurement(
        "eye tracker accuracy",
        f"accuracy {quality['accuracy_mean_dva']:.2f}° mean, "
        f"{quality['accuracy_max_dva']:.2f}° worst; "
        f"precision {quality['precision_rms_s2s_median_dva'] or float('nan'):.3f}° RMS-S2S; "
        f"gain x {gain['x'] if gain['x'] is not None else float('nan'):.2f}, "
        f"y {gain['y'] if gain['y'] is not None else float('nan'):.2f}",
        ok,
        {
            **quality,
            "window_ms": window_ms,
            "samples_px": samples,
            "calibration": calibration.summary if calibration is not None else None,
            "notes": [
                "Validation on fresh fixations after the calibration, never the calibration's "
                "own samples. Bias and accuracy say how far off; precision (RMS-S2S, as polled "
                "here, not at the device's own rate) says how noisy; gain says whether the "
                "calibration stretches or compresses the screen.",
                *(
                    []
                    if ok
                    else [
                        "Worse than 1° somewhere: recalibrate before a session with a "
                        "small fixation window."
                    ]
                ),
            ],
        },
    )


def gaze_collector(
    tracker: Any, display: Any, screen: Screen, idle: Callable[[], None] | None = None
) -> Callable[..., list[tuple[float, float]]]:
    """On the real window: draw the dot, wait for the operator's key, then
    poll gaze once per flip for the window. A window with no valid sample
    (a blink, a look away) asks again rather than inventing one.

    ``idle`` is called over and over while the dot waits for the key (the
    run's live monitor passes its ``idle``, which keeps the camera image
    moving). Without one the wait blocks on the keyboard as it always did.
    """
    from psychopy import event, visual

    def wait_for_key() -> list[str]:
        if idle is None:
            return list(event.waitKeys() or [])
        # Polled rather than blocked on, so the caller's idle work runs
        # between looks at the keyboard. getKeys also lets the window handle
        # its events, as waitKeys does. The short sleep keeps the loop from
        # spinning a core while a person decides the eye is steady.
        while True:
            keys = list(event.getKeys())
            if keys:
                return keys
            idle()
            time.sleep(KEY_POLL_S)

    dot = visual.Circle(
        display.window,
        radius=max(4.0, screen.size2px(0.2) / 2.0),
        fillColor="white",
        lineColor="white",
        units="pix",
    )

    def collect(
        position: tuple[float, float], seconds: float, echo: Callable[[str], None]
    ) -> list[tuple[float, float]]:
        while True:
            dot.pos = position
            dot.draw()
            display.flip()
            event.clearEvents()
            keys = wait_for_key()
            if keys and keys[0] == "escape":
                raise OperatorCancelled("the operator stopped the accuracy check")
            points = []
            end = time.perf_counter() + seconds
            while time.perf_counter() < end:
                dot.draw()
                display.flip()
                sample = tracker.get_gaze()
                if sample is not None:
                    points.append(screen.screen_to_centered(sample.gx, sample.gy))
            if points:
                return points
            echo("  no gaze position during the window — look at the dot and press again")

    return collect


def builtin_jobs() -> list[MeasurementJob]:
    """alhazen's own measurements, in the order they run.

    The order puts what needs nobody first (timing, read-only device
    checks), then what needs a person at the keys or a tape, then what
    needs an instrument or a container, and the tracker last: it needs the
    subject in the chair.
    """
    window = frozenset({"display"})
    return [
        MeasurementJob(
            "monitor.refresh",
            "Monitor",
            "Refresh rate & frame timing",
            "Times flips on the real window: rate against the rig file, late frames.",
            10,
            _refresh,
            affects=("refresh rate", "frame timing"),
            needs=window,
            unavailable=_needs_window,
            inputs=("flips (count)",),
            duration=JobDuration(
                _refresh_timed, f"{DEFAULT_FLIPS} flips (or input flips) at the rig's refresh rate"
            ),
        ),
        MeasurementJob(
            "monitor.photon",
            "Monitor",
            "Photon timing (photodiode vs trigger)",
            "Flashes the photodiode patch with the rig's trigger; given the NI recording "
            "of it, reports diode minus TTL. Without one it reports not measured.",
            15,
            _photon,
            affects=("display latency", "visual trigger"),
            needs=frozenset({"display", "sync"}),
            unavailable=_photon_unavailable,
            inputs=(
                "flashes (count)",
                "recording (SpikeGLX run folder)",
                "diode_channel (NI analog channel)",
                "ttl_bit (NI digital bit)",
                "max_abs_ms (ms)",
            ),
            duration=JobDuration(
                _photon_timed,
                f"{DEFAULT_PHOTON_FLASHES} flashes (or input flashes), each 1 white and "
                f"{PHOTON_GAP_FRAMES} black frames; none when reading a recording",
            ),
        ),
        MeasurementJob(
            "neural.stream",
            "Neural recording",
            "Neuropixels / imec stream",
            "Read-only look at the configured acquisition: rate, channels, raw noise.",
            20,
            _neural,
            affects=("neural recording",),
            needs=frozenset({"spikes"}),
            unavailable=_neural_unavailable,
            inputs=("listen_s (s)",),
            duration=JobDuration(
                _neural_timed, f"a {DEFAULT_LISTEN_S:g} s listening window (or input listen_s)"
            ),
        ),
        MeasurementJob(
            "reward.connection",
            "Reward",
            "Reward connection",
            "Driver, device and output channel are present. Writes no output value (a "
            "DATAPixx3 check makes one register-cache round trip).",
            30,
            _reward_connection,
            affects=("reward device",),
            unavailable=_needs_real_reward,
            duration=JobDuration(_nothing_timed, "a read-only driver query; nothing waited for"),
        ),
        MeasurementJob(
            "input.keys",
            "Keyboard & mouse",
            "Key timing & response time",
            "Poll lag (software) and flip-to-key time (person included), kept apart.",
            40,
            _keys,
            affects=("response timing",),
            needs=frozenset({"display", "keyboard"}),
            unavailable=_needs_window,
            inputs=("presses (count)",),
            subject="optional",
            duration=JobDuration(
                operator=f"{DEFAULT_PRESSES} key presses (or input presses), at the person's pace"
            ),
        ),
        MeasurementJob(
            "input.mouse",
            "Keyboard & mouse",
            "Mouse pointer gain",
            "Pointer px per cm the mouse moves on the desk, slow and fast (shows OS "
            "acceleration). Needs a real ruler beside the mouse.",
            45,
            _mouse,
            affects=("pointer gain",),
            needs=frozenset({"display", "mouse", "operator"}),
            unavailable=_needs_window,
            inputs=("distance_cm (cm, on the desk)", "passes (count)"),
            duration=JobDuration(operator="mouse passes over a measured distance, by the operator"),
        ),
        MeasurementJob(
            "monitor.geometry",
            "Monitor",
            "Viewing distance & size",
            "Tape-measured distance and ruler bar against the rig file's geometry.",
            50,
            _geometry,
            affects=("viewing distance", "pixels per degree"),
            needs=frozenset({"display", "operator"}),
            unavailable=_needs_window,
            inputs=("distance_cm (cm)", "bar_cm (cm)"),
            duration=JobDuration(operator="tape and ruler measurements typed at the rig"),
        ),
        MeasurementJob(
            "monitor.luminance",
            "Monitor",
            "Luminance & gamma",
            "Photometer readings (cd/m²) of grey levels through the identity ramp, fitted; "
            "never applied. through=correction verifies the stored gamma instead.",
            60,
            _luminance,
            affects=("gamma",),
            needs=frozenset({"display", "operator"}),
            unavailable=_needs_window,
            inputs=(
                "readings (CSV path)",
                "levels (count)",
                "instrument (text)",
                "through (identity or correction)",
                "guns (grey or rgb)",
            ),
            duration=JobDuration(operator="a photometer reading per grey level, or a CSV import"),
        ),
        MeasurementJob(
            "monitor.colour",
            "Monitor",
            "Colour (xyY)",
            "Needs a colorimeter integration alhazen does not have.",
            65,
            _unsupported,
            affects=("colour",),
            unavailable=_colour_unavailable,
        ),
        MeasurementJob(
            "reward.volume",
            "Reward",
            "Juice per pulse",
            "Delivers armed pulse trains into a beaker; µL per pulse from the volume read "
            "off it, stored as the rig's reward calibration.",
            70,
            _reward_volume,
            affects=("juice per pulse",),
            needs=frozenset({"reward", "operator", "display"}),
            unavailable=_needs_real_reward,
            inputs=(
                "trains (count)",
                "pulses (count per train)",
                "pulse_ms (ms)",
                "inter_pulse_ms (ms)",
                "volume_ml (mL)",
            ),
            results=("volume_ml",),
            duration=JobDuration(
                operator="trains chosen, armed (at the rig or on the dashboard), delivered and "
                "the beaker read"
            ),
        ),
        MeasurementJob(
            "tracker.calibration",
            "Eye tracker",
            "Calibration",
            "The tracker's own calibration procedure and its verdict.",
            80,
            _tracker_calibration,
            affects=("gaze calibration",),
            needs=frozenset({"tracker", "display"}),
            unavailable=_needs_real_tracker,
            subject="required",
            duration=JobDuration(
                operator="the tracker's own calibration, at the subject's and operator's pace"
            ),
        ),
        MeasurementJob(
            "tracker.accuracy",
            "Eye tracker",
            "Accuracy, precision & gain",
            "Fresh fixations on 5 targets after calibrating: bias, accuracy, RMS-S2S, gain.",
            85,
            _tracker_accuracy,
            affects=("gaze accuracy", "fixation windows"),
            needs=frozenset({"tracker", "display", "keyboard"}),
            requires=("tracker.calibration",),
            unavailable=_needs_real_tracker,
            inputs=("window_ms (ms)",),
            subject="required",
            duration=JobDuration(
                _accuracy_timed,
                f"{len(DEFAULT_ACCURACY_TARGETS_DVA)} targets x {DEFAULT_SAMPLE_MS:g} ms of "
                "samples (or input window_ms)",
                operator="a key press when the subject is steady on each target",
            ),
        ),
        *sync_jobs(),
    ]


def _unsupported(ctx: JobContext) -> Measurement:  # never reached: unavailable() refuses first
    raise JobUnavailable(_colour_unavailable(ctx.rig, ctx.inputs) or "not supported")


# ----------------------------------------------------------------------
# The rig's devices, opened as a session would open them
# ----------------------------------------------------------------------


def rig_devices(rig: RigConfig, *, windowed: bool = False, clock: Any = None) -> Devices:
    """Factories for a real measurement run. Each registers its release on
    the run's stack as soon as it holds the device.

    ``clock`` is the run's clock, for the tracker to stamp its frames and
    results with; given when something else reads those times on the same
    timebase (the run's live monitor). None: the tracker gets one of its own.
    """

    def open_display(stack: ExitStack) -> Any:
        from alhazen.display.psychopy_backend import PsychoPyDisplay

        display = PsychoPyDisplay(rig.monitor, windowed=windowed)
        stack.callback(display.close)
        display.open()
        # Measure mode opens with the identity ramp (config.gamma).
        open_on_identity_ramp(display)
        return display

    def tracker(stack: ExitStack) -> Any:
        from alhazen.core.clock import MonotonicClock
        from alhazen.devices.eyetracker import make_tracker

        assert rig.devices.eyetracker is not None
        window = devices.get("display")
        screen = Screen.from_monitor(rig.monitor)
        tracker_clock = clock if clock is not None else MonotonicClock()
        device = make_tracker(
            rig.devices.eyetracker,
            window,
            screen,
            tracker_clock,
            data_root=Path(rig.data_root),
        )
        device.connect()
        # shutdown(None): measure mode keeps no native eye recording — unless
        # a job ended the tracker itself to keep one (JobContext
        # .keep_tracker_recording), which hands it back first.
        stack.callback(
            lambda: None if devices.was_handed_back("tracker") else device.shutdown(None)
        )
        device.configure(screen, tracker_clock)
        return device

    def reward(stack: ExitStack) -> Any:
        from alhazen.devices.reward import make_reward

        assert rig.devices.reward is not None
        tracker_cfg = rig.devices.eyetracker
        if (
            rig.devices.reward.backend == "datapixx"
            and tracker_cfg is not None
            and tracker_cfg.backend == "viewpixx"
        ):
            # The TRACKPixx3 first, as the session builder does: both are on
            # one DATAPixx3, pypixxlib's TRACKPixx3() opens it itself, and a
            # tracker connected after the gate would have to open it again
            # (it refuses). Held for the rest of the run like any device.
            devices.get("tracker")
        dispenser = make_reward(rig.devices.reward)
        stack.callback(dispenser.close)
        return dispenser

    def spikes(stack: ExitStack) -> Any:
        from alhazen.devices.spikes import spikeglx_connection

        assert rig.devices.spikes is not None
        connection = spikeglx_connection(rig.devices.spikes)
        stack.callback(connection.close)
        return connection

    def sync(stack: ExitStack) -> Any:
        from alhazen.devices.sync import make_sync

        assert rig.devices.sync is not None
        output = make_sync(rig.devices.sync)
        stack.callback(output.close)
        return output

    def window_input(stack: ExitStack) -> Any:
        return devices.get("display")

    devices = Devices(
        {
            "display": open_display,
            "tracker": tracker,
            "reward": reward,
            "spikes": spikes,
            "sync": sync,
            "keyboard": window_input,
            "mouse": window_input,
            "operator": window_input,
        }
    )
    return devices


class WindowOperator:
    """The operator, through the rig's own window and keyboard.

    Every prompt starts from an empty key buffer, so a key pressed earlier
    (the one that launched the run, the last measurement's) can never answer
    it. Numbers are typed (digits, '.', '-'), BACKSPACE edits, ENTER accepts,
    ESC cancels the job. ``get_keys`` and ``sleep`` are injected for tests.

    ``idle`` is called on every pass of a prompt's wait, between looks at
    the keyboard: the run's live monitor passes its ``idle``, so the camera
    image and the panels stay current while a prompt is up. That includes
    the wait at the end of the run, which is when the last result is read.
    """

    def __init__(
        self,
        devices: Devices,
        get_keys: Callable[[], list[str]] | None = None,
        clear: Callable[[], None] | None = None,
        sleep: Callable[[float], None] = time.sleep,
        idle: Callable[[], None] | None = None,
    ) -> None:
        self._devices = devices
        self._get_keys = get_keys
        self._clear = clear
        self._sleep = sleep
        self._idle = idle

    def _pause(self) -> None:
        """One pass of a prompt's wait: the idle work, then a short sleep."""
        if self._idle is not None:
            self._idle()
        self._sleep(0.01)

    def _keys(self) -> list[str]:
        if self._get_keys is not None:
            return self._get_keys()
        from psychopy import event

        return list(event.getKeys())

    def _clear_keys(self) -> None:
        if self._clear is not None:
            self._clear()
            return
        from psychopy import event

        event.clearEvents()

    def _show(self, text: str) -> None:
        self._devices.get("display").show_message(text)

    def tell(self, prompt: str) -> None:
        self._show(prompt)

    def ask_number(self, key: str, prompt: str, *, unit: str, low: float, high: float) -> float:
        typed, problem = "", ""
        self._clear_keys()
        while True:
            self._show(
                f"{prompt}\n\n> {typed}_ {unit}\n\n{problem}"
                f"Type the number ({low:g} to {high:g}), ENTER to accept, "
                "ESC to stop this measurement."
            )
            for name in self._keys():
                if name == "escape":
                    raise OperatorCancelled(f"stopped at the prompt for {key}")
                if name in {"return", "enter", "num_enter"}:
                    try:
                        value = float(typed)
                    except ValueError:
                        problem = f"'{typed}' is not a number. "
                        continue
                    if low <= value <= high:
                        return value
                    problem = f"{value:g} is outside {low:g} to {high:g}. "
                elif name == "backspace":
                    typed = typed[:-1]
                elif name in {"period", "num_decimal"}:
                    typed += "."
                elif name in {"minus", "num_subtract"}:
                    typed += "-"
                elif name.startswith("num_") and name[4:].isdigit():
                    typed += name[4:]
                elif len(name) == 1 and name.isdigit():
                    typed += name
            self._pause()

    def confirm(self, key: str, prompt: str) -> bool:
        self._clear_keys()
        while True:
            self._show(f"{prompt}\n\nY: yes    N or ESC: no")
            for name in self._keys():
                if name == "y":
                    return True
                if name in {"n", "escape"}:
                    return False
            self._pause()
