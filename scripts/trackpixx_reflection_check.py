"""What the TRACKPixx3's corneal reflection read returns: a bench check.

alhazen reads each eye's corneal reflection centre beside its pupil
(``TPxGetCRCoordinatesInPixels``; devices/eyetracker/viewpixx.py) on two
assumptions that are NOT yet verified on hardware:

1. **the order**: the array is left camera eye first, the order of
   ``TPxGetPupilCoordinatesInPixels`` (REFLECTION_EYE_ORDER);
2. **the "found" test**: an eye with no reflection reads as an exact (0, 0)
   or a value that is not finite (``reflection_found``).

This script checks both, with no alhazen session in between.

    uv run python scripts/trackpixx_reflection_check.py --guided   # three prompts, a verdict
    uv run python scripts/trackpixx_reflection_check.py            # 60 s, a few lines a second

``--guided`` asks for the subject's LEFT eye to be covered, then the RIGHT
eye, then for the illuminator to be blocked briefly (a card in front of the
infrared LEDs, both eyes uncovered), samples each for about two seconds, and
prints what the reflection read did in each case and whether each assumption
held. Without ``--guided`` it prints, per position of each array, the pupil
size, the pupil centre and the reflection centre, for watching them.

Needs pypixxlib (VPixx's Software Tools) and no other program holding the
device. Nothing is written to the device and no calibration is changed.
"""

from __future__ import annotations

import argparse
import math
import time
from collections.abc import Callable, Sequence
from typing import Any, NamedTuple

# One read of the device: the pupil sizes, the pupil centres and the
# reflection centres, each as the library returned it (four values).
Sample = tuple[Sequence[float], Sequence[float], Sequence[float]]

# A position holds something when it does in at least PRESENT of a
# condition's samples, and is empty when in at most ABSENT of them.
PRESENT = 0.8
ABSENT = 0.2


def size_present(major: float, minor: float) -> bool:
    return math.isfinite(major) and major > 0.0


def centre_present(x: float, y: float) -> bool:
    """The "found" test alhazen applies to a reflection centre: finite and
    not exactly (0, 0) (viewpixx.py ``reflection_found``)."""
    return math.isfinite(x) and math.isfinite(y) and not (x == 0.0 and y == 0.0)


def positions(values: Sequence[float], present: Any) -> tuple[bool, bool]:
    """Whether the array's first and second pair each hold something."""
    return present(values[0], values[1]), present(values[2], values[3])


def describe(pupil: Sequence[float], centre: Sequence[float], reflection: Sequence[float]) -> str:
    """One line: per position, the pupil's major axis, its centre and the
    reflection's centre, ``--`` where the value says there is none."""

    def pair(values: Sequence[float], index: int) -> str:
        x, y = values[index], values[index + 1]
        return f"({x:6.1f}, {y:6.1f})" if centre_present(x, y) else "       --       "

    cells = []
    for name, index in (("1st", 0), ("2nd", 2)):
        size = f"{pupil[index]:5.1f}" if size_present(pupil[index], pupil[index + 1]) else "   --"
        cells.append(
            f"{name}: pupil {size} centre {pair(centre, index)} "
            f"reflection {pair(reflection, index)}"
        )
    return "  |  ".join(cells)


def share(samples: Sequence[Sample], which: int, present: Any) -> tuple[float, float]:
    """In what share of the samples each position of one array held
    something. ``which`` is the array's place in a Sample."""
    if not samples:
        return (0.0, 0.0)
    seen = [positions(sample[which], present) for sample in samples]
    return (
        sum(first for first, _ in seen) / len(seen),
        sum(second for _, second in seen) / len(seen),
    )


def emptied(shares: tuple[float, float]) -> int | None:
    """The one position a condition emptied (0 or 1), when exactly one is
    empty and the other holds something; None otherwise."""
    first, second = shares
    if first <= ABSENT and second >= PRESENT:
        return 0
    if second <= ABSENT and first >= PRESENT:
        return 1
    return None


def frozen(samples: Sequence[Sample], position: int) -> bool:
    """Did the reflection centre at ``position`` stay exactly the same over
    the samples? A device that keeps a lost reflection's last value reads so."""
    values = {(s[2][2 * position], s[2][2 * position + 1]) for s in samples}
    return len(values) == 1


class Verdict(NamedTuple):
    # True: held, False: did not hold, None: could not be decided.
    order_held: bool | None
    found_held: bool | None
    lines: tuple[str, ...]


def _shares_text(name: str, shares: tuple[float, float]) -> str:
    return f"{name} present in 1st: {shares[0]:.0%}, 2nd: {shares[1]:.0%}"


def verdict(
    left_covered: Sequence[Sample],
    right_covered: Sequence[Sample],
    illuminator_blocked: Sequence[Sample],
) -> Verdict:
    """What the three conditions say about the two assumptions.

    A covered eye empties one position of the pupil sizes. The order
    assumption holds when the reflection read empties the SAME position in
    both cover conditions, and fails when it empties the other one. The
    "found" test holds when a covered eye's reflection reads as none and the
    blocked illuminator's reads as none in both positions.
    """
    lines: list[str] = []
    orders: list[bool | None] = []
    founds: list[bool | None] = []
    for name, samples in (("LEFT eye covered", left_covered), ("RIGHT eye covered", right_covered)):
        pupils = share(samples, 0, size_present)
        reflections = share(samples, 2, centre_present)
        lines.append(f"{name}: {_shares_text('pupil', pupils)}")
        lines.append(f"{name}: {_shares_text('reflection', reflections)}")
        pupil_gone = emptied(pupils)
        reflection_gone = emptied(reflections)
        if pupil_gone is None:
            lines.append(
                f"  {name}: the pupil sizes did not lose exactly one position, so the cover "
                "did not hide one eye from the camera; nothing decided from this condition"
            )
            orders.append(None)
            founds.append(None)
            continue
        if reflection_gone is None:
            kept = frozen(samples, pupil_gone)
            lines.append(
                f"  {name}: the pupil left position {pupil_gone + 1} and the reflection read "
                "did not lose exactly one position"
                + (
                    f": position {pupil_gone + 1} kept one unchanging value, as if the device "
                    "holds a lost reflection's last centre"
                    if kept
                    else ""
                )
            )
            orders.append(None)
            founds.append(False)
            continue
        founds.append(True)
        orders.append(reflection_gone == pupil_gone)
        lines.append(
            f"  {name}: the pupil left position {pupil_gone + 1}, the reflection left "
            f"position {reflection_gone + 1}"
        )
    blocked = share(illuminator_blocked, 2, centre_present)
    lines.append(f"illuminator blocked: {_shares_text('reflection', blocked)}")
    if blocked[0] <= ABSENT and blocked[1] <= ABSENT:
        founds.append(True)
    elif blocked[0] >= PRESENT or blocked[1] >= PRESENT:
        lines.append(
            "  illuminator blocked: a reflection is still read; either the block did not "
            "remove it, or the device keeps a value for a lost reflection"
        )
        founds.append(False)
    else:
        founds.append(None)

    def combine(parts: Sequence[bool | None]) -> bool | None:
        if any(part is False for part in parts):
            return False
        return True if parts and all(part is True for part in parts) else None

    order_held, found_held = combine(orders), combine(founds)
    words = {True: "HELD", False: "DID NOT HOLD", None: "NOT DECIDED"}
    lines.append(
        f"assumption 1, the order (left camera eye first, as the pupil centres): "
        f"{words[order_held]}"
    )
    lines.append(
        f"assumption 2, the found test (no reflection reads as (0, 0) or not finite): "
        f"{words[found_held]}"
    )
    if order_held is not True or found_held is not True:
        lines.append(
            "Report these lines. Keep eyetracker.calibration_requires_reflection off on "
            "this rig until both read HELD."
        )
    return Verdict(order_held, found_held, tuple(lines))


PROMPTS = (
    "Cover the subject's LEFT eye (the subject's own left), then press Enter. ",
    "Uncover it and cover the subject's RIGHT eye, then press Enter. ",
    "Uncover both eyes. Press Enter, then hold a card in front of the infrared "
    "illuminator for about two seconds. ",
)


def guided(
    read: Callable[[], Sample],
    ask: Callable[[str], Any] = input,
    say: Callable[[str], Any] = print,
    seconds: float = 2.0,
    every: float = 0.05,
    sleep: Callable[[float], Any] = time.sleep,
) -> Verdict:
    """The check: ask for each condition, sample it, and decide."""
    taken: list[list[Sample]] = []
    for prompt in PROMPTS:
        ask(prompt)
        samples: list[Sample] = []
        for _ in range(max(1, round(seconds / every))):
            samples.append(read())
            sleep(every)
        say(f"  read {len(samples)} samples")
        taken.append(samples)
    result = verdict(taken[0], taken[1], taken[2])
    for line in result.lines:
        say(line)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--seconds", type=float, default=60.0, help="how long to read for")
    parser.add_argument("--every", type=float, default=0.25, help="seconds between lines")
    parser.add_argument(
        "--guided",
        action="store_true",
        help="cover each eye, block the illuminator, and print whether the assumptions held",
    )
    args = parser.parse_args()

    from pypixxlib import _libdpx as libdpx
    from pypixxlib.tracker import TRACKPixx3

    from alhazen.devices.eyetracker.viewpixx import wake_tracker

    read_reflections = getattr(libdpx, "TPxGetCRCoordinatesInPixels", None)
    if read_reflections is None:
        raise SystemExit(
            "this pypixxlib has no TPxGetCRCoordinatesInPixels: there is no reflection read "
            "to check, and alhazen reads the pupil alone on this rig"
        )
    TRACKPixx3()  # opens the DATAPixx3, as alhazen's backend does
    wake_tracker(libdpx)

    def read() -> Sample:
        libdpx.DPxUpdateRegCache()
        return (
            list(libdpx.TPxGetPupilSize()),
            list(libdpx.TPxGetPupilCoordinatesInPixels()),
            list(read_reflections()),
        )

    try:
        if args.guided:
            guided(read)
            return
        print("1st and 2nd are the positions in each array. Ctrl-C stops.")
        end = time.monotonic() + args.seconds
        while time.monotonic() < end:
            print(describe(*read()))
            time.sleep(args.every)
    except KeyboardInterrupt:
        pass
    finally:
        libdpx.DPxClose()


if __name__ == "__main__":
    main()
