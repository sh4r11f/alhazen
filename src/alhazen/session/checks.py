"""check_rig: the pre-session ritual — run it before the subject arrives.

Every check constructs the same backend objects a real session would build
(devices/*.make_*), so a clean result actually predicts a working session
rather than exercising a parallel code path that can drift from it. What it
deliberately does not do is open the subject display: a window is the one
thing that cannot be checked without becoming a session.

Every check runs, always, even after one fails: whoever came to check the
whole rig wants the complete picture from one invocation, not to fix one
problem, re-run, and only then discover a second.

Each result also carries ``evidence``: what that device actually *did*, in
numbers — the pulse width that was commanded and the one that was measured,
every sync line by name, what the recorder returned, the lag the sorter is
running at. ``ok`` answers "may the session start"; the evidence is what
makes today's checkout comparable with last week's, and it is the half that
cannot be reconstructed from scrollback. :mod:`alhazen.session.checkout`
writes it down; nothing here decides a pass on it.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from alhazen.config.models import EyeTrackerConfig, RewardPulses, RigConfig, dac_channel_of
from alhazen.core.clock import Clock, MonotonicClock
from alhazen.devices.eyetracker import EyeTracker, make_tracker
from alhazen.devices.eyetracker.calibration_targets import CalibrationTargets
from alhazen.devices.eyetracker.eye_naming import (
    camera_eye_of,
    eye_naming,
    set_eyes_line,
    unknown_eyes_notice,
)
from alhazen.devices.eyetracker.eyelink import EyeLinkEyeModeError, EyeLinkTracker
from alhazen.devices.eyetracker.procedures import PROCEDURE_TRIAL_INDEX
from alhazen.devices.eyetracker.trackpixx_setup import unset_species_notice
from alhazen.devices.recording import make_recording
from alhazen.devices.reward import make_reward
from alhazen.devices.spikes import (
    UNITS_GRACE_MS,
    UNITS_REANNOUNCE_PERIOD_MS,
    make_spikes,
)
from alhazen.devices.sync import SyncOutput, make_sync
from alhazen.display import monitors as monitor_registry
from alhazen.display.screen import Screen
from alhazen.errors import AlhazenError, DisplayError, SpikeSourceError
from alhazen.session.builder import make_tracker_health_check

log = logging.getLogger(__name__)

# One short, deliberately audible pulse: enough for whoever is standing at
# the rig to hear the valve, short enough to waste nothing.
CHECK_PULSE = RewardPulses(n_pulses=1, pulse_ms=50, inter_pulse_ms=0)

# The eye tracker's dropout test (_dropout_evidence). How long the tracker is
# watched recording normally before it is stopped: long enough for the
# longest ordinary gap between samples to show, short enough not to hold the
# checkout up. How often the session's health check is polled meanwhile —
# the frame rate of a 120 Hz rig, which is how often a session asks. How much
# later than the limit a stop may be reported and still pass: one poll, and
# on the TRACKPixx3 one device query (its reader asks every half limit). And
# how long to wait for a report at all before calling detection broken.
DROPOUT_BASELINE_S = 1.0
DROPOUT_POLL_S = 1 / 120
DROPOUT_SLACK_S = 0.05
DROPOUT_TIMEOUT_S = 2.0
# What a tracker needs to offer for the test to run (devices/eyetracker/
# protocol.py): the dropout check itself, the age it compares, and a way to
# stop its recording through the SDK behind the session's back.
DROPOUT_CAPABILITIES = ("recording_fault", "newest_sample_age_s", "simulate_dropout")


@dataclass(frozen=True)
class CheckResult:
    """One device's verdict, and what it did to earn it.

    ``evidence`` is JSON-serializable and per-device: keys mean whatever that
    device's check measured, and it is written whether the check passed or
    failed — a failure's evidence is the more useful of the two, because it
    says how far the device got before it stopped.
    """

    name: str
    ok: bool
    detail: str
    evidence: dict[str, Any] = field(default_factory=dict)


def check_rig(rig: RigConfig, pulse: bool = False) -> list[CheckResult]:
    """Check every configured device plus the data root.

    With ``pulse=True`` the reward and sync checks fire real hardware once —
    construction alone only proves the SDK imports, which is not the same as
    a pump that is plugged in. Simulated backends say so in their detail.

    A rig config that no session could ever run (a test-only backend named in
    the YAML) raises ConfigError rather than returning a failed check: that is
    a broken config, not a broken rig, and it is the same error the session
    builder would raise.
    """
    return [
        _check_config(rig),
        _check_monitor(rig),
        _check_data_root(rig),
        _check_eyetracker(rig),
        *_check_eye_naming(rig),
        *_check_species(rig),
        _check_reward(rig, pulse),
        _check_sync(rig, pulse),
        _check_recording(rig),
        _check_spikes(rig),
    ]


def _check_config(rig: RigConfig) -> CheckResult:
    # Reaching this function at all means the YAML parsed and validated.
    configured = [
        name
        for name, cfg in (
            ("eyetracker", rig.devices.eyetracker),
            ("reward", rig.devices.reward),
            ("sync", rig.devices.sync),
            ("recording", rig.devices.recording),
            ("spikes", rig.devices.spikes),
        )
        if cfg is not None
    ]
    return CheckResult(
        "config",
        True,
        f"valid — {rig.display.backend} display, devices: "
        f"{', '.join(configured) if configured else 'none configured'}",
        {
            "display_backend": rig.display.backend,
            "configured": configured,
            "data_root": str(rig.data_root),
        },
    )


def _check_eye_naming(rig: RigConfig) -> list[CheckResult]:
    """A TRACKPixx3 rig's line on whose left and right its ``eye`` names.

    Never a failure: a rig file that does not say which eye is which still
    runs, and this line is where the checkout says so.
    """
    cfg = rig.devices.eyetracker
    if cfg is None or cfg.backend != "viewpixx":
        return []
    evidence = {
        "camera_left_is": cfg.camera_left_is,
        "camera_eye": camera_eye_of(cfg.eye, cfg.camera_left_is),
        "eye_naming": eye_naming(cfg.camera_left_is),
    }
    if cfg.camera_left_is is None:
        return [
            CheckResult("eyetracker eyes", True, f"NOT KNOWN: {unknown_eyes_notice()}", evidence)
        ]
    return [
        CheckResult("eyetracker eyes", True, set_eyes_line(cfg.eye, cfg.camera_left_is), evidence)
    ]


def _check_species(rig: RigConfig) -> list[CheckResult]:
    """A TRACKPixx3 rig's line when its file names no species. Never a
    failure: the session runs, on whatever mode the device holds."""
    cfg = rig.devices.eyetracker
    if cfg is None or cfg.backend != "viewpixx" or cfg.species is not None:
        return []
    return [
        CheckResult(
            "eyetracker species", True, f"NOT SET: {unset_species_notice()}", {"species": None}
        )
    ]


def _check_monitor(rig: RigConfig) -> CheckResult:
    """Does PsychoPy know this rig's monitor, and does it still agree with it?

    The window itself cannot be checked without becoming a session, but its
    monitor registration can — and a registration that has drifted from the
    rig config is exactly what stops the window from opening at all, half an
    hour later, with a subject already in the chair.
    """
    evidence: dict[str, Any] = {
        "name": rig.monitor.name,
        "display_backend": rig.display.backend,
        "width_px": rig.monitor.width_px,
        "height_px": rig.monitor.height_px,
        "width_cm": rig.monitor.width_cm,
        "distance_cm": rig.monitor.distance_cm,
        "refresh_rate_hz": rig.monitor.refresh_rate_hz,
    }
    if rig.display.backend != "psychopy":
        return CheckResult(
            "monitor",
            True,
            f"no psychopy registration needed ({rig.display.backend} display)",
            {**evidence, "registered": None},
        )
    try:
        registration = monitor_registry.lookup(rig.monitor.name)
    except DisplayError as e:
        # A rig config that asks for the psychopy backend on a machine without
        # psychopy cannot run a session at all, so this is a rig fault, not a
        # missing niceness.
        return CheckResult("monitor", False, str(e), {**evidence, "error": str(e)})

    evidence["registered"] = registration.registered
    if not registration.registered:
        # Not a failure: sessions run unregistered, using the config's own
        # geometry. They just have no stored calibration to inherit, which is
        # worth saying rather than passing silently.
        return CheckResult(
            "monitor",
            True,
            f"{rig.monitor.name!r} is not registered with psychopy — sessions will use this "
            f"config's geometry and no stored calibration "
            f"(alhazen monitor register --rig <yaml> to add it)",
            evidence,
        )
    drift = monitor_registry.differences(rig.monitor, registration)
    evidence["differences"] = list(drift)
    if drift:
        return CheckResult(
            "monitor",
            False,
            f"{rig.monitor.name!r} disagrees with this config ({'; '.join(drift)}) — "
            f"re-register it with `alhazen monitor register --rig <yaml>`",
            evidence,
        )
    gamma = monitor_registry.format_gamma(registration.gamma)
    return CheckResult(
        "monitor",
        True,
        f"{rig.monitor.name!r} registered with psychopy, gamma {gamma}",
        {**evidence, "gamma": gamma},
    )


def _check_data_root(rig: RigConfig) -> CheckResult:
    """Prove the data root is writable now, rather than at teardown — when
    the session's only copy of its data is still in memory."""
    root = rig.data_root
    probe = root / ".alhazen-write-check"
    evidence: dict[str, Any] = {"path": str(root), "probe": probe.name}
    try:
        root.mkdir(parents=True, exist_ok=True)
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
    except OSError as e:
        return CheckResult(
            "data_root", False, f"{root} is not writable: {e}", {**evidence, "error": str(e)}
        )
    return CheckResult("data_root", True, f"{root} is writable", {**evidence, "written": True})


def _check_eyetracker(
    rig: RigConfig,
    clock: Clock | None = None,
    sleep: Callable[[float], None] | None = None,
) -> CheckResult:
    """Connect to the tracker, exercise its dropout detection, release it.

    ``clock`` and ``sleep`` are the session clock the tracker is built with
    and how the dropout test waits between polls: a real clock and a real
    sleep at the rig, a fake clock and its ``advance`` in a test, so the test
    runs in simulated time.
    """
    cfg = rig.devices.eyetracker
    if cfg is None:
        return CheckResult("eyetracker", True, "not configured on this rig", {"configured": False})
    evidence: dict[str, Any] = {
        "configured": True,
        "backend": cfg.backend,
        "host_ip": cfg.host_ip if cfg.backend == "eyelink" else None,
        "simulated": cfg.backend == "mouse_sim",
    }
    if cfg.backend == "mouse_sim":
        # Never constructed here: it needs a real window to read the mouse
        # from, and check-rig must not open one. There is no hardware behind
        # it to verify anyway.
        return CheckResult(
            "eyetracker",
            True,
            "mouse_sim — no hardware to check (simulated)",
            {**evidence, "connected": None, "connect_ms": None},
        )

    # display=None is safe: nothing called here touches the window. The
    # EyeLink's configure() does (calibration graphics), and is never called;
    # the TRACKPixx3's configure() only starts the device's recording and its
    # gaze reader, which the dropout test needs.
    clock = clock if clock is not None else MonotonicClock()
    sleep = sleep if sleep is not None else time.sleep
    screen = Screen.from_monitor(rig.monitor)
    # The calibration target the rig asks for: that it fits the screen at
    # the outermost point and that every picture it may show is the shipped,
    # unaltered file and decodes — the checks a session's configure() makes,
    # made here too so a bad target is found at check-rig, not at a session.
    # The standard still target needs none of it and is not mentioned.
    if not cfg.calibration_target.is_default:
        targets = CalibrationTargets(cfg.calibration_target)
        try:
            targets.prepare(screen, cfg.calibration_area)
        except AlhazenError as e:
            return CheckResult(
                "eyetracker",
                False,
                f"calibration target: {e}",
                {**evidence, "calibration_target": cfg.calibration_target.describe()},
            )
        evidence["calibration_target"] = cfg.calibration_target.describe()
        evidence["calibration_pictures_checked"] = len(targets.pool)
    # for_check: an EyeLink opens the Host file name kept for checks, never a
    # session's, and writes nothing under the data root.
    tracker = make_tracker(cfg, None, screen, clock, data_root=Path(rig.data_root), for_check=True)
    started = time.perf_counter()
    try:
        tracker.connect()
    except AlhazenError as e:
        # Only alhazen's own device errors are a rig fault; anything else is
        # a bug here and keeps its traceback.
        evidence["connected"] = False
        evidence["connect_ms"] = round(1000.0 * (time.perf_counter() - started), 1)
        return CheckResult("eyetracker", False, str(e), {**evidence, "error": str(e)})
    # How long the tracker took to answer, which is the tracker's actual
    # response and not a restatement of "it did not raise": a link that
    # connects in 4 s today and 40 ms last week is a network or a host that
    # has changed, and only a written number shows it.
    evidence["connect_ms"] = round(1000.0 * (time.perf_counter() - started), 1)
    evidence["connected"] = True
    # EyeLink: the name the check opened on the Host PC, and the EDFs earlier
    # runs left there (reported, not touched).
    host_file = getattr(tracker, "host_file", None)
    if host_file is not None:
        evidence["edf_host_file"] = host_file
        evidence["edf_unrecovered"] = [
            {"host_file": f.name, "destination": str(f.destination) if f.destination else None}
            for f in getattr(tracker, "unrecovered_host_files", [])
        ]
    monocular_eyelink = tracker if isinstance(tracker, EyeLinkTracker) and cfg.monocular else None
    eye_mode_detail = ""
    dropout: dict[str, Any] | None = None
    released: str | None = None
    try:
        commands = monocular_eyelink.apply_eye_mode() if monocular_eyelink is not None else ()
        dropout = _dropout_evidence(tracker, cfg, screen, clock, sleep)
        if monocular_eyelink is not None:
            eye = monocular_eyelink.recording_eye_available
            evidence["eye_mode"] = {"commands": list(commands), "eye_available": eye}
            reported = f"eyeAvailable() = {eye}" if eye is not None else "no eyeAvailable() reply"
            eye_mode_detail = f"; sent {', '.join(commands)}; {reported}"
    except EyeLinkEyeModeError as e:
        evidence["eye_mode"] = {
            "attempted_commands": list(e.attempted_commands),
            "eye_available": None,
            "error": str(e),
        }
        eye_mode_detail = f"; attempted {', '.join(e.attempted_commands)}; {e}"
    finally:
        # Released whatever the test did — even on an exception that is a
        # bug here and keeps its traceback — because nothing may be left
        # connected, or recording, behind a check. No destination: this was
        # not a session, and its test recording is not data.
        try:
            tracker.shutdown(None)
        except AlhazenError as e:
            released = str(e)
    if dropout is not None:
        evidence["dropout"] = dropout
    if released is not None:
        return CheckResult(
            "eyetracker",
            False,
            f"the tracker could not be released cleanly: {released}{eye_mode_detail}",
            {**evidence, "error": released},
        )
    # Named by what the experimenter would have to go and check: an EyeLink
    # is reached over the network, so the IP is the useful half of the
    # message; a TRACKPixx3 is inside the display chassis and has no address
    # to get wrong, so printing one would be noise at best and misleading at
    # worst.
    where = f" at {cfg.host_ip}" if cfg.backend == "eyelink" else ""
    # How long the link took to answer is a number to compare between
    # checkouts, not something to read out loud at the rig: it goes in the
    # record. Whether a dropout is noticed is said on the line, because a
    # tracker whose dropouts go unnoticed is one to fix before the session.
    responded = f"{cfg.backend}{where} responded{eye_mode_detail}"
    if dropout is None:
        return CheckResult("eyetracker", False, responded, evidence)
    if not dropout["tested"]:
        return CheckResult("eyetracker", True, responded, evidence)
    if not dropout["ok"]:
        return CheckResult("eyetracker", False, f"{responded}, but {dropout['verdict']}", evidence)
    return CheckResult("eyetracker", True, f"{responded}; {dropout['verdict']}", evidence)


def _dropout_evidence(
    tracker: EyeTracker,
    cfg: EyeTrackerConfig,
    screen: Screen,
    clock: Clock,
    sleep: Callable[[float], None],
) -> dict[str, Any]:
    """Exercise the dropout detection a session relies on, on the real
    tracker, and write down how it did. ``ok`` in the result is the verdict.

    Three steps, each with the session's own code:

    1. **Record normally.** Open a recording segment as a trial does
       (``start_trial``; the TRACKPixx3 is configured first, which starts its
       recording and gaze reader and needs no window), and poll the session's
       own health check (``make_tracker_health_check``) at a session's frame
       rate for DROPOUT_BASELINE_S. Nothing may be reported: a check that
       fires on a tracker recording normally would abort every trial. The
       longest the tracker went without a new sample is written down, which
       is what ``max_sample_gap_ms`` has to stay clear of.
    2. **Stop the recording through the vendor SDK**, behind the session's
       back (``simulate_dropout``: the EyeLink's ``stopRecording()``, the
       TRACKPixx3's ``TPxDisableFreeRun()``) — the stop a session must notice.
    3. **Time the report.** Poll the health check until it reports. It
       passes within the limit plus DROPOUT_SLACK_S. The detail it gave is
       written down: it is the sentence a session's row would carry.

    Also written down: what one health-check call cost here, on the healthy
    path and on the call that caught the stop — the per-frame price of the
    check in a session, measured on this machine rather than assumed.

    A tracker without the capabilities (DROPOUT_CAPABILITIES) is not tested,
    and the record says so.
    """
    if not all(hasattr(tracker, name) for name in DROPOUT_CAPABILITIES):
        return {"tested": False, "ok": None, "verdict": "no dropout detection to exercise"}
    limit_s = cfg.sample_gap_limit_s
    evidence: dict[str, Any] = {
        "tested": True,
        "ok": False,
        "limit_ms": round(limit_s * 1000.0, 1),
        "baseline_s": DROPOUT_BASELINE_S,
        "poll_ms": round(DROPOUT_POLL_S * 1000.0, 1),
        "longest_gap_ms": None,
        "false_alarm": None,
        "check_us_mean": None,
        "check_us_max": None,
        "stopped_by": None,
        "detected": False,
        "latency_ms": None,
        "detail": None,
        "detecting_check_us": None,
        "verdict": "",
    }
    check = make_tracker_health_check(tracker)

    def timed_check() -> tuple[Any, float]:
        # Wall-clock microseconds for one call, whatever clock the tracker
        # runs on: the cost is this machine's, the time the test's.
        began = time.perf_counter()
        failed = check()
        return failed, (time.perf_counter() - began) * 1e6

    try:
        if cfg.backend == "viewpixx":
            tracker.configure(screen, clock)
        tracker.start_trial(PROCEDURE_TRIAL_INDEX, "check-rig dropout test")
        try:
            _watch_and_stop(tracker, evidence, limit_s, clock, sleep, timed_check)
        finally:
            tracker.stop_trial()
    except AlhazenError as e:
        # The device failed the test itself — a recording that would not
        # start, a stop the SDK refused: detection could not be shown to
        # work, which on a real tracker is a fault in its own right.
        evidence["error"] = str(e)
        evidence["ok"] = False
        evidence["verdict"] = f"the dropout test could not run: {e}"
    return evidence


def _watch_and_stop(
    tracker: Any,
    evidence: dict[str, Any],
    limit_s: float,
    clock: Clock,
    sleep: Callable[[float], None],
    timed_check: Callable[[], tuple[Any, float]],
) -> None:
    """Steps 1 to 3 of _dropout_evidence, filling in ``evidence``."""
    costs: list[float] = []
    longest = 0.0
    began = clock.now()
    while clock.now() - began < DROPOUT_BASELINE_S:
        failed, cost = timed_check()
        costs.append(cost)
        age = tracker.newest_sample_age_s()
        if age is not None:
            longest = max(longest, age)
        if failed is not None:
            evidence["false_alarm"] = failed.detail
            evidence["verdict"] = (
                f"the dropout check fired while the tracker was recording normally — it would "
                f"abort every trial: {failed.detail}"
            )
            return
        sleep(DROPOUT_POLL_S)
    evidence["longest_gap_ms"] = round(longest * 1000.0, 1)
    evidence["check_us_mean"] = round(sum(costs) / len(costs), 1)
    evidence["check_us_max"] = round(max(costs), 1)

    evidence["stopped_by"] = tracker.simulate_dropout()
    stopped = clock.now()
    budget_s = limit_s + DROPOUT_SLACK_S
    while clock.now() - stopped <= DROPOUT_TIMEOUT_S:
        failed, cost = timed_check()
        if failed is not None:
            latency_ms = round((clock.now() - stopped) * 1000.0, 1)
            evidence.update(
                detected=True,
                latency_ms=latency_ms,
                detail=failed.detail,
                detecting_check_us=round(cost, 1),
            )
            if latency_ms <= budget_s * 1000.0:
                evidence["ok"] = True
                evidence["verdict"] = (
                    f"a stop through the SDK was reported in {latency_ms:.0f} ms "
                    f"(limit {limit_s * 1000:g} ms)"
                )
            else:
                evidence["verdict"] = (
                    f"a stop through the SDK was reported only after {latency_ms:.0f} ms, past "
                    f"the {limit_s * 1000:g} ms limit (+{DROPOUT_SLACK_S * 1000:g} ms for polling)"
                )
            return
        sleep(DROPOUT_POLL_S)
    evidence["verdict"] = (
        f"a stop through the SDK was NOT reported within {DROPOUT_TIMEOUT_S:g} s — dropout "
        f"detection is not working on this tracker, and a session would run on after it stops "
        f"recording"
    )


def _check_reward(rig: RigConfig, pulse: bool) -> CheckResult:
    cfg = rig.devices.reward
    if cfg is None:
        return CheckResult("reward", True, "not configured on this rig", {"configured": False})
    simulated = " (simulated)" if cfg.backend == "simulated" else ""
    evidence: dict[str, Any] = {
        "configured": True,
        "backend": cfg.backend,
        "device": cfg.device,
        "channel": cfg.channel,
        "voltage": cfg.voltage,
        "simulated": cfg.backend == "simulated",
        "pulsed": pulse,
        "n_pulses": CHECK_PULSE.n_pulses if pulse else 0,
        "commanded_ms": float(CHECK_PULSE.pulse_ms) if pulse else None,
        "measured_ms": None,
    }
    if cfg.backend == "datapixx":
        # The gate's own facts, and what the duration below means for it.
        evidence["line"] = cfg.line
        evidence["polarity"] = cfg.polarity
        evidence["pump"] = cfg.pump.model_dump() if cfg.pump is not None else None
        analog = dac_channel_of(cfg.channel) is not None
        evidence["notes"] = [
            (
                "Without --pulse nothing is played: the DATAPixx3 is opened, its DAC settings "
                "and the TRACKPixx3's analog-output mode are read (register-cache round trips: "
                "DPxUpdateRegCache writes libdpx's cache back, then reads), and the only "
                "analog-output write is the gate's own DAC channel set to its rest level and "
                "read back (register evidence, not a measurement of the pin's voltage). No "
                "digital output is touched."
                if analog
                else "Without --pulse nothing is played: the DATAPixx3 is opened, its "
                "digital-output modes are read (register-cache round trips: DPxUpdateRegCache "
                "writes libdpx's cache back, then reads), and the only digital-output write is "
                "the gate's own bit set to rest and read back (register evidence, not a "
                "measurement of the pin)."
            ),
            "With --pulse, the gate's length is the DATAPixx3's own schedule; measured_ms is "
            "the wall clock across the call (start, completion polling, rest read-back), not "
            "a measurement of the pump, which runs at the rate set on its panel.",
        ]
    try:
        reward = make_reward(cfg)
    except AlhazenError as e:
        return CheckResult("reward", False, str(e), {**evidence, "error": str(e)})
    preflight = getattr(reward, "preflight", None)  # a DATAPixx3 gate's register state
    if isinstance(preflight, dict):
        evidence["preflight"] = dict(preflight)
    try:
        if pulse:
            # Wall-clock across the delivery call. On the NI-DAQ backend that
            # call writes the buffer and blocks until the device says it has
            # played out, so the number is the pulse the hardware ran — which
            # is what sets the volume the subject got. It is NOT an
            # independent measurement of the valve: a measured 50 ms with a
            # disconnected solenoid still reads 50 ms. On a simulated backend
            # nothing is played out at all, so it reads ~0 and says so.
            started = time.perf_counter()
            reward.deliver(CHECK_PULSE)
            evidence["measured_ms"] = round(1000.0 * (time.perf_counter() - started), 1)
            train = getattr(reward, "last_train", None)  # a DATAPixx3 gate's schedule
            if isinstance(train, dict):
                evidence["train"] = dict(train)
    except AlhazenError as e:
        # Closed even after a failed pulse: a DATAPixx3 gate returns its line
        # to rest and releases the device on close. A close that fails too
        # is said beside the pulse's error, which stays the verdict.
        try:
            reward.close()
        except AlhazenError as closing:
            evidence["close_error"] = str(closing)
        return CheckResult("reward", False, str(e), {**evidence, "error": str(e)})
    try:
        reward.close()
    except AlhazenError as e:
        return CheckResult("reward", False, str(e), {**evidence, "error": str(e)})
    fired = f", fired one {CHECK_PULSE.pulse_ms} ms pulse" if pulse else ""
    return CheckResult(
        "reward", True, f"{cfg.backend} on {cfg.device}/{cfg.channel}{fired}{simulated}", evidence
    )


def _check_sync(rig: RigConfig, pulse: bool) -> CheckResult:
    cfg = rig.devices.sync
    if cfg is None:
        return CheckResult("sync", True, "not configured on this rig", {"configured": False})
    simulated = " (simulated)" if cfg.backend in ("simulated", "none") else ""
    # "none" wires nothing at all, so there is nothing to pulse either.
    lines = sorted(set(cfg.event_lines.values())) if cfg.backend != "none" else []
    # Every line by name, with the events mapped onto it: the record has to be
    # checkable against the wiring diagram line by line, and a count of three
    # cannot be. Events are listed because a line is only as good as what the
    # session will actually send down it.
    events_by_line: dict[str, list[str]] = {line: [] for line in lines}
    for event, line in sorted(cfg.event_lines.items()):
        if line in events_by_line:
            events_by_line[line].append(event)
    per_line: list[dict[str, Any]] = [
        {
            "line": line,
            "events": events_by_line[line],
            "pulsed": False,
            "commanded_ms": float(cfg.pulse_ms),
            "measured_ms": None,
        }
        for line in lines
    ]
    evidence: dict[str, Any] = {
        "configured": True,
        "backend": cfg.backend,
        "simulated": cfg.backend in ("simulated", "none"),
        "pulse_requested": pulse,
        "lines": per_line,
    }
    sync: SyncOutput | None = None
    try:
        sync = make_sync(cfg)
        if pulse:
            for entry in per_line:
                started = time.perf_counter()
                sync.pulse(entry["line"])
                # The NI-DAQ backend holds the line high for cfg.pulse_ms with
                # a sleep, so measured-vs-commanded here is how much the host
                # overshot — a line measured at 8 ms against a commanded 2 ms
                # is a pulse a recorder may read as a different event.
                entry["measured_ms"] = round(1000.0 * (time.perf_counter() - started), 1)
                entry["pulsed"] = True
    except AlhazenError as e:
        return CheckResult("sync", False, str(e), {**evidence, "error": str(e)})
    finally:
        # A real sync backend holds its digital-output tasks open for its
        # whole life; leaking them from a short CLI invocation would block
        # the very session that is about to start.
        if sync is not None:
            sync.close()
    fired = f", pulsed {len(lines)}" if pulse else f", {len(lines)}"
    return CheckResult("sync", True, f"{cfg.backend}{fired} line(s){simulated}", evidence)


def _check_recording(rig: RigConfig) -> CheckResult:
    """Is the recorder where the rig config says it is?

    The failure this catches is the one that actually happens: an acquisition
    host's share that did not mount, discovered after a session rather than
    before it.
    """
    cfg = rig.devices.recording
    if cfg is None:
        return CheckResult("recording", True, "not configured on this rig", {"configured": False})
    simulated = " (simulated)" if cfg.backend == "simulated" else ""
    data_dir = Path(cfg.data_dir)
    evidence: dict[str, Any] = {
        "configured": True,
        "backend": cfg.backend,
        "data_dir": str(cfg.data_dir),
        "run_glob": cfg.run_glob,
        "exists": data_dir.exists(),
        # What check() handed back, verbatim: None is the recorder saying
        # nothing is wrong, and a sentence is the recorder saying what is.
        "returned": None,
    }
    try:
        recorder = make_recording(cfg)
        problem = recorder.check()
    except AlhazenError as e:
        return CheckResult("recording", False, str(e), {**evidence, "error": str(e)})
    evidence["returned"] = problem
    if problem is not None:
        return CheckResult("recording", False, problem, evidence)
    detail = f"{cfg.backend} at {cfg.data_dir}{simulated}"
    if cfg.verify != "off":
        # What the recorder says it is doing, now. A rig-level answer: it
        # belongs to no session, and each session takes its own at its start
        # (recording_pointer.yaml). Under "require" a recorder that is not
        # verified to be saving fails here as it would fail the session.
        status = recorder.verify_now()  # type: ignore[attr-defined]
        evidence["verification"] = {
            "mode": cfg.verify,
            "expected_run": cfg.expected_run,
            "scope": "rig-level: bound to no session",
            **status.to_dict(),
        }
        said = (
            f"verified saving {status.file_base}"
            if status.verified
            else f"NOT verified ({status.state}: {status.reason})"
        )
        detail = f"{detail}; {said}"
        if cfg.verify == "require" and not status.verified:
            return CheckResult("recording", False, detail, evidence)
    return CheckResult("recording", True, detail, evidence)


def _check_spikes(rig: RigConfig) -> CheckResult:
    """Can the live spike stream actually be opened?

    Connects the same way a session would — server reachable, an
    acquisition running, the stream present, the channel list valid — and
    closes again without starting the fetch thread. The failure this
    catches is SpikeGLX left un-started (or its command server disabled),
    discovered here rather than with the subject in the chair.

    The ``sorted_stream`` backend needs more than a connect, because a
    ZeroMQ SUB socket connects to an endpoint nobody is publishing on and
    reports success. So that backend is checked by listening (below), which
    is the only thing that can tell a running sorter from a dead one.
    """
    cfg = rig.devices.spikes
    if cfg is None:
        return CheckResult("spikes", True, "not configured on this rig", {"configured": False})
    evidence: dict[str, Any] = {
        "configured": True,
        "backend": cfg.backend,
        "address": cfg.address if cfg.backend == "sorted_stream" else None,
        "simulated": cfg.backend == "simulated",
        "connected": False,
        "units": None,
        # The sorter's delay, measured against the rig's delay_reference;
        # None is "unknown", with the reason in lag_unknown_because. Never
        # the age of its last message, which is message_age_ms.
        "lag_ms": None,
        "lag_uncertainty_ms": None,
        "lag_unknown_because": None,
        "lag_provenance": None,
        "message_age_ms": None,
        "dropped_messages": None,
        "gaps_known": None,
        "listened_s": None,
        "publishing": None,
        "units_announced": None,
        "reported": None,
    }
    source = make_spikes(cfg)
    try:
        source.connect()
        evidence["connected"] = True
        detail = (
            _listen_for_units(source, cfg, evidence)
            if cfg.backend == "sorted_stream"
            else source.describe()
        )
        evidence["reported"] = detail
    except AlhazenError as e:
        # One path for every way this can go wrong, including a stream that
        # is publishing but unusable. A listen that returned its error as a
        # detail string would report it under an OK, which is the exact
        # false clean bill of health this backend's check exists to refuse.
        return CheckResult("spikes", False, str(e), {**evidence, "error": str(e)})
    finally:
        # Nothing must be left holding the command-server connection or the
        # socket: the session that is about to start needs both.
        source.close()
    simulated = " (simulated)" if cfg.backend == "simulated" else ""
    return CheckResult("spikes", True, f"{detail}{simulated}", evidence)


def check_spikes(rig: RigConfig) -> CheckResult:
    """check-rig's spike-stream check on its own, for measure mode's neural
    job: the same connect-and-listen, the same evidence."""
    return _check_spikes(rig)


# How long check-rig keeps listening, past the units announcement, for a
# timed message whose delay the reference can measure.
_DELAY_LISTEN_S = 1.0


def _listen_for_units(source: Any, cfg: Any, evidence: dict[str, Any]) -> str:
    """Wait for the sorter to announce ``units``, then report the lag.

    check-rig is *by definition* a late joiner: the sorter has been
    publishing since long before anyone ran a check. So this waits for a
    re-announcement, not for a first announcement — the contract requires
    one at least every ``UNITS_REANNOUNCE_PERIOD_MS`` precisely so that this
    wait terminates on a healthy rig (docs/live-spikes.md). Timed messages
    arriving first are held by the source, not refused; if they were
    refused, a FAIL here would be the normal outcome on a working sorter.

    Polls synchronously rather than starting the background thread, for the
    same reason every other check avoids one: a check that leaves a thread
    running has changed the rig it was asked to inspect. The wait is the
    configured heartbeat timeout, since a stream that has not said anything
    within its own silence budget is by definition not publishing.

    The lag is the number the phase-2 bring-up gate is about: how far
    behind the acquisition the sorter's output is, and therefore how long a
    consumer will wait for a window to close. It is the sorter's delay
    measured against the rig's ``delay_reference``
    (devices/sorter_delay.py), and unknown without one.

    Raises ``SpikeSourceError`` for every failure, including nothing
    arriving at all, so the caller has one path to report rather than a
    string it has to inspect. ``evidence`` is filled in as the listen
    proceeds, so a raise still leaves behind how long it listened and whether
    anything was publishing — which is the whole difference between the two
    failures, written down instead of only said.
    """
    clock = MonotonicClock()
    source.configure(clock)
    # Two budgets, because there are two failures. Silence is judged against
    # the stream's own silence budget. A stream that is talking but has not
    # announced itself is judged against the announcement grace instead,
    # which has nothing to do with heartbeats and must not be shortened by a
    # rig that tightened them.
    silence_budget_s = max(cfg.heartbeat_timeout_ms / 1000.0, 0.5)
    units_budget_s = max(silence_budget_s, UNITS_GRACE_MS / 1000.0)
    started = time.monotonic()
    budget_s = silence_budget_s
    while time.monotonic() < started + budget_s:
        source.poll_reference_once()
        source.poll_once()
        if source.n_channels:
            break
        if source.awaiting_units:
            budget_s = units_budget_s
        time.sleep(0.02)
    evidence["listened_s"] = round(time.monotonic() - started, 2)
    # Two separate facts, and the pair is what names the fault: something on
    # the endpoint at all, and a timebase from it.
    evidence["publishing"] = bool(source.n_channels or source.awaiting_units)
    evidence["units_announced"] = bool(source.n_channels)
    if not source.n_channels:
        if source.awaiting_units:
            # The distinction worth making: something IS publishing, so the
            # endpoint and the sorter are alive; what is missing is the one
            # message carrying the sample rate. Saying "nothing is
            # publishing" here would send the experimenter to restart a
            # sorter that is running fine.
            raise SpikeSourceError(
                f"the sorted stream at {cfg.address} is publishing, but the sorter never "
                f"re-announced units within {units_budget_s:g} s. check-rig joins a stream "
                f"already in progress, so the contract requires a 'units' message at least "
                f"every {UNITS_REANNOUNCE_PERIOD_MS / 1000.0:g} s (docs/live-spikes.md); "
                f"without one the sample rate and timebase are unrecoverable for any late "
                f"subscriber, and every spike would land at the same instant"
            )
        raise SpikeSourceError(
            f"no units message from the sorted stream at {cfg.address} within "
            f"{silence_budget_s:g} s — is the real-time sorter running and publishing?"
        )
    # The lag is the sorter's delay: how long after a sample was acquired
    # the sorter's word that it is covered arrives here. It is measured
    # against the rig's delay_reference or it is unknown; what the arrival
    # of the sorter's own messages gives is their age, reported under that
    # name. With a reference, listen a little longer for a timed message
    # that can be measured: the first ones may precede its first reading.
    delay = source.sorter_delay
    measure_until = time.monotonic() + (_DELAY_LISTEN_S if cfg.delay_reference is not None else 0)
    while not delay.known and time.monotonic() < measure_until:
        time.sleep(0.02)
        source.poll_reference_once()
        source.poll_once()
        delay = source.sorter_delay
    if delay.known:
        evidence["lag_ms"] = delay.delay_ms
        evidence["lag_uncertainty_ms"] = delay.uncertainty_ms
        evidence["lag_provenance"] = delay.provenance
        lag = f"lag {delay.delay_ms:.0f} ± {delay.uncertainty_ms:.0f} ms"
    else:
        evidence["lag_unknown_because"] = delay.reason
        lag = f"lag unknown ({delay.reason})"
    age = source.message_age_s(clock.now())
    if age is not None:
        evidence["message_age_ms"] = round(1000.0 * age, 1)
    batch = source.drain()
    evidence["units"] = source.n_channels
    evidence["dropped_messages"] = source.dropped_messages
    evidence["gaps_known"] = batch.gaps_known
    return f"{source.describe_stream()}, {lag}"


def format_result(result: CheckResult) -> str:
    return f"{'OK  ' if result.ok else 'FAIL'} {result.name}: {result.detail}"


__all__ = ["CheckResult", "check_rig", "format_result"]
