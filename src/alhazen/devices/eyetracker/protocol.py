"""The eye-tracker seam: what a gaze sample is, and what every backend does.

Coordinate contract, stated once here because getting it wrong is invisible
until analysis: a ``GazeSample`` is in **screen px** (origin top-left, y grows
down) — the frame trackers natively speak — while phases see **centered px**
(origin at the screen centre, y up). The conversion happens in exactly one
place, the session builder's input-provider closure, and nowhere else.

``t`` is the *session* clock's time, not the tracker's own. Every other timed
thing (events, flips, commands) is stamped on that same clock, so gaze can be
compared against them with no epoch or unit conversion. The tracker's native
clock reappears only offline, in the EDF, where the messages we write into it
provide the alignment.

``t`` also names *which* sample this is: it is when the sample was taken, or
failing that when the backend first read it — never simply "now". A tracker
whose newest sample has not changed since the last call hands back the same
``t``, which is what lets a phase that measures speed count only new
samples. A backend that restamped a repeat with the current time would make
every repeat look like a sample at zero speed.

``time_base`` says which of those ``t`` is (``TIME_BASE_*``). On the
TRACKPixx3 it is the device's own timestamp for the sample, mapped to the
session clock by a running fit of the two clocks (``device_sample``;
trackpixx_clock.py), and ``t_read`` is when the backend read it, so their
difference is how old the sample was. Where the device returned no
timestamp, or there is no fit yet, ``t`` is the read time and ``time_base``
says ``read``. A read time is not when the eye was there.

``seq`` is for a backend that cannot keep the promise about repeats with
``t`` alone: a TRACKPixx3 report stamped when it was read gets a new ``t``
on every read, though the device goes on answering with the same data.
There ``seq`` is a counter that advances only when the device returned new
data, and ``sample_identity`` — ``seq`` when the backend sets it, else ``t``
— is what a validation or drift correction compares to tell a new sample
from a repeat (procedures.py). None on every other backend.

Beyond the protocol, a backend may offer *optional capabilities* that
the session's eye-tracker monitor (session/eyetracker.py) looks for with
``hasattr`` and does without when absent. They are not protocol members on
purpose: an experiment package's own fake tracker satisfies ``EyeTracker``
today, and must go on doing so without growing methods it has no use for.

- ``camera_frame() -> CameraFrame``: the tracker's current eye image, for
  the live monitor. Raises ``TrackerError`` when the device cannot supply one.
  A backend whose device says where it found each eye in that image fills
  the frame's ``eyes`` (``CameraEye``), and the live monitor draws a circle
  on each.
- ``eye_status() -> str``: one line saying which eyes the camera sees now.
- ``iris_size() -> int`` and ``set_iris_size(px: int) -> int``: the expected
  iris size, in camera px, that a camera tracker searches its image for (the
  TRACKPixx3). The setter returns what the device holds afterwards; it raises
  ``ValueError`` for a size outside the range and ``TrackerError`` when the
  device refuses it or holds something else.
- ``led_intensity() -> int`` and ``set_led_intensity(level: int) -> int``: the
  infrared illuminator level (TRACKPixx3, 1-8, or 1-15 for a declared
  monkey on a rig whose ``species`` is ``nhp``), with the same contract.
- ``reported_settings() -> ReportedSettings`` (settings.py): what the device
  or its vendor library says the tracker is set to — the sampling rate, the
  filters, the pupil and corneal-reflection modes, the parser, the
  illuminator level, the firmware and library versions — with every setting
  it cannot report named and the reason, and what the backend applied or
  measured kept apart from what the device answered. The session writes it into
  session.json before trial 1 and again at teardown. It reads the device and
  must not raise for a setting that cannot be read: that setting goes in
  ``not_reported``. The EyeLink and the TRACKPixx3 offer it.
- ``pupil_threshold() -> int | None`` and ``set_pupil_threshold(value: int)
  -> int``: the fixed grey level under which the image may be pupil, 0 for
  automatic. The getter says what this tracker set, None when it set none.
- ``set_progress_hook(hook: ProgressHook | None)``: a callable the backend
  calls from inside its blocking ``calibrate()`` with ``(stage, detail)`` —
  ``("calibrating", "target 3 of 9 · eyes: both tracked")`` — so the
  live monitor can follow a procedure the render thread is busy running.
- ``set_calibration_target_hook(hook: TargetAcceptedHook | None)``: a callable
  the backend calls once per calibration point in a walk, with the point's
  one-based number and how it was accepted. ``"manual"``: at the
  experimenter's accept (SPACE, or the live monitor's Resume), as it is
  pressed. ``"auto"``: when the automated routine takes the point — after
  sampling it (the TRACKPixx3), or inferred from nothing weaker than the
  device going on to a new point or giving a good result (the EyeLink,
  eyelink_drive.py). A point paid at a press is not reported again.
- ``set_calibration_accept_pays(mode: AcceptPays)``: when an experimenter's
  accept is reported to that hook. ``"press"`` (the default): as above.
  ``"measured"``: not at the press, but when the point is
  sampled (the TRACKPixx3) or inferred taken (the EyeLink), still as
  ``"manual"``; the mouse stand-in, which samples nothing,
  reports no manual accept. An automated accept is reported the same way
  in both.
- ``camera_capabilities(context: CameraContext) -> Sequence[Capability]`` and
  ``camera_action(request: CameraRequest) -> CameraOutcome``: what the live
  monitor's Camera setup can show and do on this tracker beyond the numeric
  settings above, and one named action (camera_setup.py). A capability the
  backend cannot back with its SDK is declared greyed with the reason, or
  left out (``camera_unavailable: Mapping[slot, reason]`` says why a whole
  place is empty). ``camera_action`` never retries and never reports
  "confirmed" without reading the device afterwards.
- ``camera_phase() -> str`` and ``camera_fit_is_fresh() -> bool | None``: for
  a tracker whose own host runs the calibration (the EyeLink). The first says
  what the host is doing now ("setup" on its camera setup screen), the second
  whether the host fitted a calibration after the last tracking action sent
  to it; None when it cannot tell, which is treated as no.
- ``set_idle_hook(hook: Callable[[], None] | None)``: called by such a
  tracker from its host's key poll, so the session can take camera-setup
  requests off the queue while no frame and no progress report arrives.
- ``set_command_source(source: CommandSource | None)``: a callable the
  backend's own calibration walk reads between its key reads, for the live
  monitor's buttons: ``source(accepted)`` returns the commands it can act on
  now, by name, oldest first — ``"resume"`` (what SPACE does: start at the
  guide, accept the target), ``"back"`` (BACKSPACE), ``"pause"`` (the stop
  key), ``"skip_target"`` (leave the target unaccepted, where the walk can)
  and ``"new_picture"`` (another picture on the target up) — and only those
  of ``accepted``; the others wait for a later read.
  Offered by every backend whose calibration alhazen runs: the TRACKPixx3,
  the mouse stand-in, and the EyeLink. The EyeLink's camera section is not
  among them: it is opened and worked by ``camera_action``.
- ``set_calibration_rng(rng: numpy.random.Generator)``: the generator a
  random calibration picture order is dealt from — the session seed's
  ``calibration_target`` stream, handed over by the session builder before
  the tracker connects (calibration_targets.py). The EyeLink and TRACKPixx3
  backends offer it; a tracker that draws no target need not.
- ``calibration_targets`` (a ``CalibrationTargets`` attribute): the target
  the tracker's calibration draws, with its picture deck and record of what
  was shown. The session's validation and drift correction draw the same
  target from it (procedures.py), so the deck carries on from the
  calibration; a tracker without it gets the rig's choice drawn by the
  session (session/eyetracker.py). The EyeLink and TRACKPixx3 offer it.

Three more serve dropout detection (docs/eye-tracker.md, "When the tracker
drops out"), offered by the backends that stream real samples — the EyeLink
and the TRACKPixx3:

- ``recording_fault() -> str | None``: None while the recording segment
  ``start_trial`` opened is still delivering (and when none is open — that
  is ``is_recording()``'s to say), otherwise what failed, in words: which
  signal fired and what the device answered. The session's tracker health
  check calls it every frame (session/builder.py), so it must be cheap: a
  backend watches its newest sample's age and asks the device anything only
  once that has gone stale. Once it has reported a fault it repeats the
  same words until the next ``start_trial``, and asks nothing more.
- ``newest_sample_age_s() -> float | None``: how long, on the session clock,
  since the newest sample arrived — what ``recording_fault`` compares with
  the limit. ``alhazen check-rig`` records its largest value while the
  tracker records normally, which is what a limit is tuned from.
- ``simulate_dropout() -> str``: stop the open recording through the vendor
  SDK *without telling the backend*, the way a Host PC's operator or another
  program would, and say what was done. ``alhazen check-rig`` only: it is
  how the check proves ``recording_fault`` sees a real stop.

- ``native_samples(t_start, t_end) -> NativeSamples | None``: the tracker's
  own samples between two session-clock times, at its native rate, with a
  NaN position where a sample carried none (data_quality.py). A validation
  computes each target's precision and data loss from these where a backend
  has them (the TRACKPixx3's schedule recording), and from its own
  once-per-frame reads, said as such, where not. None: nothing to hand over.

``is_recording()`` itself is a flag the backend keeps — True from
``start_trial`` to ``stop_trial`` — and asks no device anything. That is
what procedures.py relies on to tell whether a segment is already open, and
it is why it cannot see a recording that died mid-trial on its own.
"""

from __future__ import annotations

from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol, runtime_checkable

from alhazen.core.clock import Clock
from alhazen.display.screen import Screen

# What a GazeSample's ``t`` is the time of. Always on the session clock; the
# name says which moment.
# - device_sample: the tracker's own timestamp for the sample, mapped to the
#   session clock (the TRACKPixx3, through its running clock fit).
# - first_read: when the backend first read the sample; a later read of the
#   same sample keeps it (the EyeLink).
# - read: when the backend read the sample, new on every read (the TRACKPixx3
#   without a usable device timestamp, the mouse stand-in).
# Neither read time is when the eye was where the sample says: the sample is
# older than its read by the tracker's delay and the wait to be read.
TIME_BASE_DEVICE_SAMPLE = "device_sample"
TIME_BASE_FIRST_READ = "first_read"
TIME_BASE_READ = "read"


@dataclass(frozen=True)
class GazeSample:
    """One gaze reading in screen px, stamped on the session clock."""

    gx: float
    gy: float
    t: float
    # Which device report this is, for a backend whose ``t`` cannot say (see
    # the module docstring); None where ``t`` already does.
    seq: int | None = field(default=None, compare=False)
    # What ``t`` is the time of (the TIME_BASE_* names above); None from a
    # backend that does not say.
    time_base: str | None = field(default=None, compare=False)
    # The session clock when the backend read this sample from its device,
    # where that is not ``t``; None where the backend does not keep it.
    t_read: float | None = field(default=None, compare=False)


def sample_identity(sample: GazeSample) -> float:
    """What names this sample among the tracker's samples: equal for a
    repeat of the same sample, different for a new one."""
    return sample.t if sample.seq is None else float(sample.seq)


@dataclass(frozen=True)
class CalibrationTarget:
    """One calibration target, and where the fitted gaze model puts each eye's
    fixation on it: one point of the plot LabMaestro shows after a calibration.

    Positions are the device's own frame, centered px with y up, which is the
    frame the target was drawn in. An eye the device did not measure at this
    target has no fitted position and no error. ``left`` and ``right`` are
    the subject's eyes or the sides of the camera image, as the result's
    ``eye_naming`` says.
    """

    target_px: tuple[float, float]
    left_px: tuple[float, float] | None
    right_px: tuple[float, float] | None
    left_error_deg: float | None
    right_error_deg: float | None


@dataclass(frozen=True)
class CalibrationEye:
    """What a calibration walk measured for one eye the device calibrated,
    under the name the eye is shown by (the result's ``eye_naming``).
    ``required`` says whether it is an eye the walk REQUIRED (the eye the
    session reads; both for ``average``) or the other eye of a binocular
    rig, which the device fits too and nothing is refused for.

    Target numbers count from 1, as the walk's own lines do ("target 3 of
    9"). ``unmeasured_targets`` are the targets whose last sample returned no
    raw vector for this eye; ``reflection_at_accept`` is, per target in
    order, whether the tracker reported a corneal reflection for this eye
    when the target was accepted (None: not read, or the target was never
    accepted). The errors are the in-sample fitted ones, over the measured
    targets, and None when no fit could be evaluated.

    ``n_looks`` is how many times the walk looked at the eyes (once per
    refresh of its eye line, from the first target to the last accept);
    ``pupil_fraction`` the fraction of those in which this eye had a pupil,
    ``reflection_fraction`` the fraction in which it had a pupil and a
    corneal reflection (None when the reflection was never read). Both are
    None when the walk made no look.
    """

    eye: str
    n_measured: int
    unmeasured_targets: tuple[int, ...] = ()
    worst_error_deg: float | None = None
    worst_target: int | None = None
    mean_error_deg: float | None = None
    reflection_at_accept: tuple[bool | None, ...] = ()
    required: bool = True
    n_looks: int = 0
    pupil_fraction: float | None = None
    reflection_fraction: float | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "eye": self.eye,
            "n_measured": self.n_measured,
            "unmeasured_targets": list(self.unmeasured_targets),
            "worst_error_deg": self.worst_error_deg,
            "worst_target": self.worst_target,
            "mean_error_deg": self.mean_error_deg,
            "reflection_at_accept": list(self.reflection_at_accept),
            "required": self.required,
            "n_looks": self.n_looks,
            "pupil_fraction": self.pupil_fraction,
            "reflection_fraction": self.reflection_fraction,
        }


@dataclass(frozen=True)
class TargetShown:
    """One calibration target as it was shown: where, which picture, when.

    ``ordinal`` counts every target shown by this tracker in the session,
    from 1, across calibrations — with the session seed it is what makes a
    random picture's choice recoverable (the ``calibration_target`` stream is
    drawn once per picture shown). ``image`` is None for the standard target.
    ``target_px`` is centered px, y up, the frame the target was drawn in.
    """

    ordinal: int
    target_px: tuple[float, float]
    image: str | None
    t: float  # session clock, when it appeared
    # The size it was drawn at when the tracker sampled it, as a multiple of
    # its still size: 1 for a still target, the pulse's ``min_scale`` for a
    # pulsating standard target, the size it had for a pulsating picture.
    # None: not sampled (a target of a validation or a drift correction,
    # which read gaze over time, or one never accepted).
    sample_scale: float | None = None
    # When its ring stopped (motion: ring_knock), on the session clock: the
    # moment gaze was seen on the target or it was accepted. None for a
    # motion that does not stop, and for a target left before it did.
    motion_stopped_t: float | None = None
    # What stopped it: ``on_target`` (gaze was seen on the target, a walk
    # with a position estimate only), ``accepted`` (the target was taken:
    # the experimenter's accept or the routine's, whatever the error) or
    # ``ended`` (the tracker took the target down).
    motion_stopped_by: str | None = None
    # The walk's skip command left this target unaccepted and unpaid.
    skipped: bool = False
    # The walk's new-picture command put this picture on the target already
    # up: the same position as the entry before, the next picture of the deck.
    new_picture: bool = False


@dataclass(frozen=True)
class HostOutcome:
    """What a tracker says of a calibration it fitted, as evidence beside
    what alhazen saw it do (an EyeLink's result code and text).

    ``code`` is its numeric result and ``message`` its text, read apart and
    kept apart. ``ok`` follows the code alone: None when it gave none.
    """

    ok: bool | None  # None: aborted, or the host did not say
    code: int | None  # the host's result code, None when it gave none
    message: str = ""  # the host's own text, verbatim
    aborted: bool = False
    # The code is the host's "no reply yet" (an EyeLink's NO_REPLY): it sent
    # no result for this procedure.
    no_reply: bool = False
    # Why the code or the text could not be read, when one could not.
    code_error: str = ""
    message_error: str = ""
    # The tracker answered with text and never with a code: its numeric
    # result is not available on this link.
    text_only: bool = False
    # Why ``ok`` is None when the host did answer something (a result held
    # from before this procedure, say), in words.
    detail: str = ""

    def describe(self) -> str:
        """The verdict, then the code and the text, each named as what it is."""
        said: list[str] = []
        if self.code_error:
            said.append(f"result code not read: {self.code_error}")
        elif self.no_reply:
            said.append(f"no result code (NO_REPLY, {self.code})")
        elif self.code is not None:
            said.append(f"result code {self.code}")
        if self.message_error:
            said.append(f"text not read: {self.message_error}")
        elif self.message:
            said.append(f"text {self.message!r}")
        if self.detail:
            said.append(self.detail)
        verdict = (
            "aborted"
            if self.aborted
            else {True: "good", False: "NOT good", None: "result unknown"}[self.ok]
        )
        return f"{verdict} ({'; '.join(said)})" if said else verdict

    def describe_evidence(self) -> str:
        """What the tracker said, with no verdict drawn from it: for a
        calibration that stands on what alhazen saw."""
        if self.ok is True:
            return f"the tracker confirms it (result code {self.code})"
        if self.code_error:
            said = f"the tracker's result code could not be read ({self.code_error})"
        elif self.no_reply:
            said = f"the tracker gives no result code (NO_REPLY, {self.code})"
        elif self.code is not None:
            said = f"the tracker's result code is {self.code}"
        else:
            said = "the tracker gave no result code"
        if self.detail:
            said += f", {self.detail}"
        if self.message:
            said += f", its text is {self.message!r}"
        return said

    def as_dict(self) -> dict[str, Any]:
        record: dict[str, Any] = {
            "ok": self.ok,
            "code": self.code,
            "message": self.message,
            "aborted": self.aborted,
        }
        if self.no_reply:
            record["no_reply"] = True
        if self.text_only:
            record["text_only"] = True
        for name in ("code_error", "message_error", "detail"):
            if getattr(self, name):
                record[name] = getattr(self, name)
        return record


@dataclass(frozen=True)
class CalibrationResult:
    """What a backend can say about the calibration it just ran.

    ``aborted`` means the experimenter stopped it (ESC) and the device keeps
    whatever calibration it had before — so an aborted result says nothing
    about the tracker's state, and ``ok`` is None. Otherwise ``ok`` is None
    only when the backend has no way to ask its device whether the fit took
    (a real EyeLink whose SDK could not answer); never for want of asking.
    ``note`` is the backend's own account of what happened — "aborted at
    target 3 of 9", the device's own result message — and is shown on the
    live monitor beside the verdict.
    """

    ok: bool | None
    layout: str  # the target layout walked, e.g. "HV9"
    n_targets: int  # how many targets that layout has
    eye: str  # which eye(s) were calibrated, in the backend's own words
    advance: str  # "manual" or "auto": how the walk moved between targets
    t: float  # session clock, when the procedure finished
    note: str = ""
    aborted: bool = False
    # Each target's fitted gaze per eye, for a backend that can compute it
    # (the TRACKPixx3); empty otherwise, and the panel is then a stat tile.
    targets: tuple[CalibrationTarget, ...] = ()
    # What the target looked like (CalibrationTargetConfig.describe()), and
    # every target shown during the procedure, in order. Empty for a backend
    # that draws none (the stand-ins).
    target_style: str = ""
    shown: tuple[TargetShown, ...] = ()
    # What the tracker itself said of the fit, where it fits it (the
    # EyeLink): its result code and text, as evidence. ``host_validation``
    # is in older records only; no calibration sets it now.
    host_calibration: HostOutcome | None = None
    host_validation: HostOutcome | None = None
    # A TRACKPixx3's: whose left and right ``eye`` and ``targets`` name,
    # "subject" or "camera" (the sides of the camera image, when the rig file
    # does not say which is the subject's left eye), and the camera eye the
    # session reads. None for a tracker that has no such distinction.
    eye_naming: str | None = None
    camera_eye: str | None = None
    # A TRACKPixx3's: what the walk measured for each eye it required, in
    # shown names; empty for a tracker that does not check its targets.
    required_eyes: tuple[CalibrationEye, ...] = ()
    # Whether each target's sample could be checked for a measurement: True
    # (checked), False (this vendor library returns no raw vectors, so ``ok``
    # is the device's word alone), None (not such a tracker, or no walk).
    targets_verified: bool | None = None
    # The rig's limit on a required eye's worst fitted error, when it sets
    # one (``calibration_max_fit_error_deg``).
    max_fit_error_deg: float | None = None
    # The device state the walk started from (a TRACKPixx3's): what was
    # cleared and the camera's search limits. None: not such a tracker, or
    # the walk never began.
    device_state: dict[str, Any] | None = None
    # A TRACKPixx3's: the same record for each eye the device calibrated
    # that the walk did not require (the eye a binocular session does not
    # read). Empty on a monocular rig, where only the required eye is
    # calibrated, and with ``eye: average``, which requires both.
    other_eyes: tuple[CalibrationEye, ...] = ()

    @property
    def calibrated_eyes(self) -> tuple[CalibrationEye, ...]:
        """Every calibrated eye's record, required or not, left before right."""
        return tuple(sorted((*self.required_eyes, *self.other_eyes), key=lambda e: e.eye))

    def better_other_eye(self) -> CalibrationEye | None:
        """The calibrated eye the session does not read, when it fitted
        better than the one it reads by a clear margin: a mean fitted error
        under half the read eye's, with at least as many targets measured.
        None otherwise, and whenever there is not exactly one eye of each
        kind with a fitted error. Informational: ``ok`` never follows it."""
        if len(self.required_eyes) != 1 or len(self.other_eyes) != 1:
            return None
        (read,), (other,) = self.required_eyes, self.other_eyes
        if read.mean_error_deg is None or other.mean_error_deg is None:
            return None
        clear = other.mean_error_deg < read.mean_error_deg / 2.0
        return other if clear and other.n_measured >= read.n_measured else None

    def measurement_record(self) -> dict[str, Any]:
        """The fields above as a record keeps them (the CALIBRATION event,
        the calibration ledger); empty for a tracker that has none."""
        if (
            self.targets_verified is None
            and not self.required_eyes
            and not self.other_eyes
            and self.device_state is None
        ):
            return {}
        return {
            "targets_verified": self.targets_verified,
            "required_eyes": [eye.as_dict() for eye in self.required_eyes],
            "max_fit_error_deg": self.max_fit_error_deg,
            "device_state": self.device_state,
            "other_eyes": [eye.as_dict() for eye in self.other_eyes],
        }

    @property
    def verdict(self) -> str:
        """The one word a panel leads with."""
        if self.aborted:
            return "aborted"
        return {True: "calibrated", False: "NOT calibrated", None: "result unknown"}[self.ok]

    def summary(self) -> str:
        """One line for a log or a panel."""
        line = (
            f"{self.verdict}: {self.layout} ({self.n_targets} targets), {self.eye}, {self.advance}"
        )
        return f"{line} — {self.note}" if self.note else line


@dataclass(frozen=True)
class CameraEye:
    """Where the tracker found one eye in a ``CameraFrame``, for the circle
    the live monitor draws on it.

    Everything is in the px of that frame's own ``pixels``: ``x`` to the
    right from the left edge, ``y`` down from the top edge (so the pupil is
    at ``pixels[round(y), round(x)]``), and ``iris_px`` the diameter of the
    iris the tracker is looking for. A backend that shrinks its image for
    the live monitor shrinks these with it.
    """

    # "left" or "right": the subject's eye where the backend knows it, else
    # the side of the camera image (a TRACKPixx3 whose rig file does not say)
    eye: str
    x: float
    y: float
    iris_px: float
    # Where the tracker reports this eye's corneal reflection, in the same
    # px; None when it reports none, or the backend cannot read it
    # (``CameraFrame.reflections_read`` says which).
    reflection_x: float | None = None
    reflection_y: float | None = None
    # The fitted pupil's semi-axes (major, minor) in the same px, from a
    # backend that reads them; None otherwise.
    pupil_semi_px: tuple[float, float] | None = None


@dataclass(frozen=True)
class EyeGrey:
    """One found eye's grey levels in a camera frame, on the camera's own 0
    to 255 scale: the median inside the pupil and the median in the ring
    between the pupil and the iris circle. None where no pixel of the image
    falls in that region. ``eye`` is named as ``CameraEye.eye`` is."""

    eye: str
    pupil: float | None
    iris: float | None


@dataclass(frozen=True)
class CameraGrey:
    """A camera frame's grey levels, 0 to 255: the mean of the whole image
    and one ``EyeGrey`` per eye the tracker found in it."""

    mean: float
    eyes: tuple[EyeGrey, ...] = ()


@dataclass(frozen=True)
class CameraFrame:
    """The tracker's eye image: 8-bit grey, ``pixels[row, column]`` with row
    0 at the top, stamped on the session clock when it was read.

    ``eyes`` is where the tracker found each eye in this image, read with it.
    An empty tuple means it looked and found none; None means this backend
    cannot say where the eyes are, and the live monitor then draws the image
    with no markers and no word about them.
    """

    pixels: Any  # numpy uint8 array of shape (height, width)
    t: float
    eyes: tuple[CameraEye, ...] | None = None
    # Whether the backend read the corneal reflections with this frame. False
    # leaves "an eye is tracked" meaning "a pupil was fitted", as before.
    reflections_read: bool = False
    # The image's grey levels, measured on the full-resolution frame it was
    # read as; None from a backend that does not measure them.
    grey: CameraGrey | None = None
    # The same image in colour, uint8 of shape (height, width, 3), from a
    # backend whose image carries colours that mean something (the EyeLink
    # Host PC's palette, threshold colours and overlays). Optional beside
    # ``pixels``, never instead of it: None from a grey-only camera.
    rgb: Any = None


# What a backend calls, from inside a blocking procedure, to say how far it
# has got: ``hook(stage, detail)``. See the module docstring.
ProgressHook = Callable[[str, str], None]

# How a walk's target was accepted: by the experimenter (a key at the rig or
# the live monitor's Resume) or by the automated routine. ``manual_sent`` is
# the experimenter's accept sent to a tracker that does not say whether it
# took the target (the EyeLink's Host-driven calibration): the experimenter's
# judgement that the eye was on the target, not the tracker's acceptance.
AcceptedHow = Literal["manual", "auto", "manual_sent"]
MANUAL: AcceptedHow = "manual"
AUTO: AcceptedHow = "auto"
MANUAL_SENT: AcceptedHow = "manual_sent"

# When an experimenter's accept is paid (the task's ``reward.accept_pays``).
# ``measured``: not at the press, but when the device or the walk has sampled
# or measured the target, as an automated accept is. ``press`` (the default):
# at the press.
AcceptPays = Literal["measured", "press"]
PAYS_MEASURED: AcceptPays = "measured"
PAYS_AT_PRESS: AcceptPays = "press"

# What stopped a ring that runs until its target is fixated
# (TargetShown.motion_stopped_by).
STOPPED_ON_TARGET = "on_target"
STOPPED_ACCEPTED = "accepted"
STOPPED_ENDED = "ended"

# Called with the one-based target index and how the target was accepted.
TargetAcceptedHook = Callable[[int, AcceptedHow], None]

# What a backend's calibration walk reads the live monitor's commands from:
# ``source(accepted)`` -> the names it can act on now. See the module docstring.
CommandSource = Callable[[Collection[str]], list[str]]


@dataclass(frozen=True)
class HostShape:
    """A shape for the EyeLink Host PC's operator display — the fixation and
    region windows drawn over the live eye image so the experimenter can see
    where the subject has to look. Screen px; ``kind="cross"`` uses only
    (x1, y1), ``kind="box"`` uses all four corners. Never drawn on the
    subject-facing window."""

    kind: Literal["cross", "box"]
    x1: int
    y1: int
    x2: int = 0
    y2: int = 0


@runtime_checkable
class EyeTracker(Protocol):
    """Every backend satisfies this structurally — none of them inherit it.

    ``get_gaze()`` returning None is the *normal* signal for "no verifiable
    position right now" (blink, track loss, no sample yet), not an error: the
    blink rule (core/trial.CircleRegion) turns that None into "outside every
    region", so fixation is never credited when it cannot be verified.
    """

    def connect(self) -> None: ...

    def configure(self, screen: Screen, clock: Clock) -> None:
        """Hand the backend the screen geometry and the SESSION clock.

        The clock is part of the contract, not a convenience: a ``GazeSample``
        carries ``t`` on the session clock, and a backend that reaches for
        ``time.monotonic()`` instead has quietly introduced a second clock
        into a session that is supposed to have exactly one (invariant 2).
        Every backend takes it, whether it stamps samples from it or reads
        them from the vendor's own stream.
        """
        ...

    def calibrate(self) -> CalibrationResult | None:
        """Run the backend's calibration; blocks until it is done or aborted.

        Returns what the backend can say about the outcome, or None from a
        backend that has nothing to calibrate (the mouse, a scripted replay)
        — the monitor treats None as "no result", never as success.
        """
        ...

    def start_trial(self, trial_index: int, status: str) -> None: ...

    def stop_trial(self) -> None:
        """Idempotent: the runner guarantees this runs in a ``finally``, so it
        may be called on a trial that never started recording."""
        ...

    def is_recording(self) -> bool: ...

    def get_gaze(self) -> GazeSample | None: ...

    def send_message(self, text: str) -> None: ...

    def draw_host_overlay(self, shapes: list[HostShape]) -> None:
        """Draw the coming trial's shapes on the tracker's operator display.
        Called before that trial's ``start_trial()``, never during a
        recording: an EyeLink's Host PC draws only while offline."""
        ...

    def shutdown(self, recording_destination: Path | None, /) -> None:
        """Release the device and leave its native eye recording at this path.

        The path is the run directory's base name carrying the EyeLink's
        ``.edf`` suffix — historical, because the EDF was the first and for a
        while the only native recording alhazen retrieved. The *suffix* is the
        backend's to replace: a TRACKPixx3 writes CSV, so the viewpixx backend
        takes the stem and adds its own files. Only the directory and the
        stem are a promise the runner makes.

        Positional-only so that the parameter's name is not part of the
        contract: an experiment package that implements this protocol should
        be free to call it whatever its own recording is.
        """
        ...
