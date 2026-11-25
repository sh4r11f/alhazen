"""Which position in each TRACKPixx3 per-eye array is which eye?

The rig test that settles it (docs/eye-tracker.md, "The rig test: cover one
eye"), with no alhazen session and no naming of alhazen's in between: this
reads the device's arrays as they come and says, for each array, which of its
two positions has an eye in it.

    uv run python scripts/trackpixx_eye_order.py            # 60 s, a line every half second

Seat a subject so the camera sees both eyes (every array should read
``1st: eye  2nd: eye``), then hold a card in front of the subject's LEFT eye
and read the line; repeat with the RIGHT eye.

- ``gaze``    TPxBestPolyGetEyePosition, calibrated screen position. Needs a
              calibration on the device; without one both positions read
              ``--`` and ``raw`` answers instead.
- ``raw``     the same call's raw eye vectors (pupil to corneal reflection).
- ``pupil``   TPxGetPupilSize.
- ``centre``  TPxGetPupilCoordinatesInPixels, with each x in camera px, so
              the side of the camera image each position is on can be read
              too. A position with no centre (zeros, or not a number) reads
              ``--``; if the device keeps a covered eye's last centre instead,
              the number stays and ``pupil`` is the array to go by.

pypixxlib documents all four LEFT eye first. alhazen reads ``gaze`` and
``raw`` RIGHT eye first (NATIVE_EYE_ORDER) and the two pupil arrays LEFT
first (PUPIL_EYE_ORDER), both in devices/eyetracker/viewpixx.py. With the
subject's LEFT eye covered:

- the 1st position of an array goes ``--``: that array is LEFT eye first,
  as pypixxlib says;
- the 2nd goes ``--``: it is RIGHT eye first.

If the answer is the same with the RIGHT eye covered, the card is not what
changed the reading: fix the camera's view and start again. VPixx names eyes
as the camera image shows them, which on a mirrored set-up is the other way
round from the subject's own; the ``centre`` x values say which.

Needs pypixxlib (VPixx's Software Tools) and no other program holding the
device. Nothing is written to the device and no calibration is changed.
"""

from __future__ import annotations

import argparse
import math
import time
from collections.abc import Sequence
from typing import Any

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


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--seconds", type=float, default=60.0, help="how long to read for")
    parser.add_argument("--every", type=float, default=0.5, help="seconds between lines")
    args = parser.parse_args()

    from pypixxlib import _libdpx as libdpx
    from pypixxlib.tracker import TRACKPixx3

    from alhazen.devices.eyetracker.viewpixx import read_device_gaze, wake_tracker

    TRACKPixx3()  # opens the DATAPixx3, as alhazen's backend does
    wake_tracker(libdpx)
    read_centres = getattr(libdpx, "TPxGetPupilCoordinatesInPixels", None)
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
