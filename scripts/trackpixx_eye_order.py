"""Which eye is which on a TRACKPixx3: the cover test, read straight off the device.

The rig test behind ``devices.eyetracker.camera_left_is`` (docs/eye-tracker.md,
"The rig test: cover one eye"), with no alhazen session in between.

    uv run python scripts/trackpixx_eye_order.py --guided   # the test: two prompts, a verdict
    uv run python scripts/trackpixx_eye_order.py            # 60 s, a line every half second

``--guided`` asks for the subject's LEFT eye to be covered, samples for about
two seconds, asks for the RIGHT eye, samples again, and prints the verdict
and the line for the rig file: ``camera_left_is: subject_right`` (the eye on
the left of the camera image is the subject's right eye, a camera facing the
subject) or ``camera_left_is: subject_left`` (the camera sees a mirror
image). It decides from the gaze report when the device holds a calibration,
and from the pupil sizes and pupil centres when it does not. It says so,
and gives no verdict, when the arrays disagree with each other or when
covering an eye changed nothing. It never decides from the raw eye vectors.

Without ``--guided`` it prints, for each array, which of its two positions
has an eye in it:

- ``gaze``    TPxBestPolyGetEyePosition, calibrated screen position. Needs a
              calibration on the device; without one both positions read
              ``--``.
- ``raw``     the same call's raw eye vectors (pupil to corneal reflection).
              Shown, never decided from: in the rig measurement of 3 December
              2026 (a tabletop TRACKPixx3 rig) they kept reporting an eye in
              both positions with one eye closed, with and without a
              calibration.
- ``pupil``   TPxGetPupilSize.
- ``centre``  TPxGetPupilCoordinatesInPixels, with each x in camera px, so
              the side of the camera image each position is on can be read
              too. A position with no centre (zeros, or not a number) reads
              ``--``; if the device keeps a covered eye's last centre instead,
              the number stays and ``pupil`` is the array to go by.

VPixx's left and right are the sides of the camera image. alhazen reads
``gaze`` and ``raw`` RIGHT camera eye first (NATIVE_EYE_ORDER) and the two
pupil arrays LEFT camera eye first (PUPIL_EYE_ORDER), both in
devices/eyetracker/viewpixx.py. In the measurement above, with only the
subject's LEFT eye open the gaze report's 1st pair and the pupil arrays' 2nd
position held the eye: the camera's right, so ``camera_left_is:
subject_right``.

Needs pypixxlib (VPixx's Software Tools) and no other program holding the
device. Nothing is written to the device and no calibration is changed.
"""

from __future__ import annotations

import argparse
import math
import time
from collections.abc import Callable, Sequence
from typing import Any, NamedTuple

LOST_PX = 9000.0  # the device's "no eye" coordinate (viewpixx.py TRACKING_LOST_PX)


def gaze_present(x: float, y: float) -> bool:
    """A calibrated position: finite and not the lost sentinel."""
    return math.isfinite(x) and math.isfinite(y) and abs(x) < LOST_PX and abs(y) < LOST_PX


def raw_present(x: float, y: float) -> bool:
    """A measured raw vector: finite, and not the zeros of an unwritten buffer."""
    return gaze_present(x, y) and not (x == 0.0 and y == 0.0)


def size_present(major: float, minor: float) -> bool:
    return math.isfinite(major) and major > 0.0


def positions(values: Sequence[float], present: Any) -> tuple[bool, bool]:
    """Whether the array's first and second pair each hold an eye."""
    return present(values[0], values[1]), present(values[2], values[3])


def describe(
    gaze: Sequence[float],
    raw: Sequence[float],
    pupil: Sequence[float],
    centre: Sequence[float] | None,
) -> str:
    """One line: for each array, what its 1st and 2nd position hold."""

    def cell(name: str, pair: tuple[bool, bool]) -> str:
        first, second = ("eye" if seen else "--" for seen in pair)
        return f"{name} 1st: {first:<3} 2nd: {second:<3}"

    cells = [
        cell("gaze", positions(gaze, gaze_present)),
        cell("raw", positions(raw, raw_present)),
        cell("pupil", positions(pupil, size_present)),
    ]
    if centre is not None:
        # The x in camera px where there is a pupil centre, ``--`` where the
        # device reports none (zeros, or a value that is not a number).
        first, second = (
            f"{centre[index]:7.1f}" if raw_present(centre[index], centre[index + 1]) else "     --"
            for index in (0, 2)
        )
        cells.append(f"centre x 1st: {first} 2nd: {second}")
    return "  |  ".join(cells)


# One read of the device: the gaze report, its raw vectors, the pupil sizes
# and the pupil centres (None when this pypixxlib has no call for them).
Sample = tuple[Sequence[float], Sequence[float], Sequence[float], Sequence[float] | None]

# The camera eye (VPixx's name, a side of the camera image) in the 1st and the
# 2nd position of each array: viewpixx.py NATIVE_EYE_ORDER for the gaze
# report, PUPIL_EYE_ORDER for the pupil sizes and centres.
CAMERA_EYE_AT: dict[str, tuple[str, str]] = {
    "gaze": ("right", "left"),
    "pupil": ("left", "right"),
    "centre": ("left", "right"),
}
# A position holds an eye when it does in at least PRESENT of a condition's
# samples, and is empty when in at most ABSENT of them.
PRESENT = 0.8
ABSENT = 0.2


def presence(samples: Sequence[Sample]) -> dict[str, tuple[float, float]]:
    """For each deciding array, the share of ``samples`` in which its 1st and
    its 2nd position held an eye. The raw vectors are not among them."""
    seen: dict[str, list[tuple[bool, bool]]] = {"gaze": [], "pupil": [], "centre": []}
    for gaze, _raw, pupil, centre in samples:
        seen["gaze"].append(positions(gaze, gaze_present))
        seen["pupil"].append(positions(pupil, size_present))
        if centre is not None:
            seen["centre"].append(positions(centre, raw_present))
    return {
        name: (
            sum(first for first, _ in pairs) / len(pairs),
            sum(second for _, second in pairs) / len(pairs),
        )
        for name, pairs in seen.items()
        if pairs
    }


def emptied(share: tuple[float, float]) -> int | None:
    """The position (0 or 1) a cover emptied: empty while the other holds an
    eye. None when both hold one, neither does, or it is in between."""
    first, second = share
    if first <= ABSENT and second >= PRESENT:
        return 0
    if second <= ABSENT and first >= PRESENT:
        return 1
    return None


class Verdict(NamedTuple):
    """What the cover test found. ``camera_left_is`` is the value for the rig
    file, or None when the test did not decide; ``decided_by`` the arrays it
    was decided from; ``lines`` what to print."""

    camera_left_is: str | None
    decided_by: tuple[str, ...] = ()
    lines: tuple[str, ...] = ()


def array_says(
    name: str, left_covered: tuple[float, float], right_covered: tuple[float, float]
) -> str | None:
    """What one array says ``camera_left_is`` is, or None when covering did
    not empty one position with the left eye covered and the other with the
    right."""
    with_left, with_right = emptied(left_covered), emptied(right_covered)
    if with_left is None or with_right is None or with_left == with_right:
        return None
    # The position emptied by covering the subject's LEFT eye is that eye's.
    subjects_left = CAMERA_EYE_AT[name][with_left]
    return "subject_left" if subjects_left == "left" else "subject_right"


def verdict(left_covered: Sequence[Sample], right_covered: Sequence[Sample]) -> Verdict:
    """Decide ``camera_left_is`` from the samples taken with the subject's
    left eye covered and with the right eye covered.

    From the gaze report when the device holds a calibration (the report has
    a position in either condition), from the pupil sizes and centres
    otherwise. No verdict when the deciding arrays disagree, when any array
    that answers contradicts them, or when covering changed nothing. The raw
    eye vectors are never consulted.
    """
    if not left_covered or not right_covered:
        return Verdict(None, lines=("No samples were read: nothing to decide from.",))
    with_left, with_right = presence(left_covered), presence(right_covered)
    says = {
        name: array_says(name, with_left[name], with_right[name])
        for name in CAMERA_EYE_AT
        if name in with_left and name in with_right
    }
    lines = [
        f"{name:<6} left covered: 1st {with_left[name][0]:4.0%} 2nd {with_left[name][1]:4.0%}"
        f"  |  right covered: 1st {with_right[name][0]:4.0%} 2nd {with_right[name][1]:4.0%}"
        f"  ->  {says[name] or 'no answer'}"
        for name in says
    ]
    calibrated = max(*with_left["gaze"], *with_right["gaze"]) > ABSENT
    deciding = ("gaze",) if calibrated else tuple(n for n in ("pupil", "centre") if n in says)
    lines.append(
        "The device holds a calibration: decided from the gaze report."
        if calibrated
        else "No calibrated gaze on the device: decided from the pupil sizes and centres."
    )
    answers = {name: says[name] for name in says if says[name] is not None}
    if len(set(answers.values())) > 1:
        lines.append(
            "NO VERDICT: the arrays disagree with each other ("
            + ", ".join(f"{name}: {value}" for name, value in answers.items())
            + "). Report this; do not set camera_left_is from it."
        )
        return Verdict(None, lines=tuple(lines))
    decided = tuple(name for name in deciding if says.get(name) is not None)
    if not decided:
        lines.append(
            "NO VERDICT: covering an eye changed nothing in "
            + (" or ".join(deciding) or "any array")
            + ". Check that the cover hides the eye from the camera and that the camera sees "
            "both eyes without it, then run the test again."
        )
        return Verdict(None, lines=tuple(lines))
    value = answers[decided[0]]
    lines.append(
        "The eye on the left of the camera image is the subject's "
        + ("RIGHT eye (the camera faces the subject)." if value == "subject_right" else "")
        + ("LEFT eye (the camera sees a mirror image)." if value == "subject_left" else "")
    )
    lines.append("Rig file, under devices.eyetracker:")
    lines.append(f"    camera_left_is: {value}")
    return Verdict(value, decided, tuple(lines))


def guided(
    read: Callable[[], Sample],
    ask: Callable[[str], Any] = input,
    say: Callable[[str], Any] = print,
    seconds: float = 2.0,
    every: float = 0.05,
    sleep: Callable[[float], Any] = time.sleep,
) -> Verdict:
    """The cover test: ask for each eye to be covered, sample, and decide."""
    taken: list[list[Sample]] = []
    for eye in ("LEFT", "RIGHT"):
        ask(f"Cover the subject's {eye} eye (the subject's own {eye.lower()}), then press Enter. ")
        samples: list[Sample] = []
        for _ in range(max(1, round(seconds / every))):
            samples.append(read())
            sleep(every)
        say(f"  read {len(samples)} samples with the {eye} eye covered")
        taken.append(samples)
    result = verdict(taken[0], taken[1])
    for line in result.lines:
        say(line)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--seconds", type=float, default=60.0, help="how long to read for")
    parser.add_argument("--every", type=float, default=0.5, help="seconds between lines")
    parser.add_argument(
        "--guided",
        action="store_true",
        help="the cover test: asks for each eye to be covered and prints camera_left_is",
    )
    args = parser.parse_args()

    from pypixxlib import _libdpx as libdpx
    from pypixxlib.tracker import TRACKPixx3

    from alhazen.devices.eyetracker.viewpixx import read_device_gaze, wake_tracker

    TRACKPixx3()  # opens the DATAPixx3, as alhazen's backend does
    wake_tracker(libdpx)
    read_centres = getattr(libdpx, "TPxGetPupilCoordinatesInPixels", None)

    def read() -> Sample:
        report = read_device_gaze(libdpx)  # refreshes the register cache first
        centre = list(read_centres()) if read_centres is not None else None
        return report.screen, report.raw, list(libdpx.TPxGetPupilSize()), centre

    if args.guided:
        try:
            guided(read)
        finally:
            libdpx.DPxClose()
        return
    print("cover the subject's LEFT eye, read a line; then the RIGHT eye. Ctrl-C stops.")
    end = time.monotonic() + args.seconds
    try:
        while time.monotonic() < end:
            report = read_device_gaze(libdpx)  # refreshes the register cache first
            centre = list(read_centres()) if read_centres is not None else None
            print(describe(report.screen, report.raw, list(libdpx.TPxGetPupilSize()), centre))
            time.sleep(args.every)
    except KeyboardInterrupt:
        pass
    finally:
        libdpx.DPxClose()


if __name__ == "__main__":
    main()
