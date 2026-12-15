"""The rig's reward calibration: how many µL one pulse of a given width delivers.

Measured, never assumed. The Measure rig's "Juice per pulse" job
(modes/measure_builtin.py) delivers armed pulse trains into a beaker, asks
the operator for the volume they read off it, and records the result here,
in a file beside the rig config, as the gamma fit is kept
(config/gamma.py): ``rig-lab.yaml`` → ``rig-lab.reward.yaml``.

The decision this module hides is what counts as a measured volume for a
pulse: one entry per pulse width, measured at the pulse spacing the reward
uses (`spacing_refusal`), on the same line (device/channel)
at the same voltage the rig drives now — and, for a pump driven through its
gate (a DATAPixx3 line), with the same gate polarity and the same declared
pump settings (``RewardHwConfig.calibration_identity``: a syringe pump's
volume per gate is its rate times the gate's length, so a calibration made
at another rate or syringe is not a calibration of this line). A width that
was never measured, or a line, voltage, polarity or pump setting that changed
since, has no volume: `ul_per_pulse` returns None and every caller says "not
measured" rather than scale from another width (the valve is not linear near
its opening time). An NI-DAQ entry carries neither polarity nor pump, which
is exactly what an NI-DAQ line's identity asks for.

The file, schema 1::

    schema_version: 1
    widths:
      "200":
        ul_per_pulse: 118.5
        pulse_ms: 200
        line: Dev1/ao0
        voltage: 5.0
        measured_at: "2026-10-08T14:30:00+00:00"
        trains: 10
        pulses_per_train: 10
        inter_pulse_ms: 200
        volume_ml: 11.85
        previous: [ ...earlier entries for this width, newest first... ]

A DATAPixx3 gate's entry adds ``backend: datapixx``, ``polarity`` and
``pump: {model, syringe_diameter_mm, rate_ul_per_min}`` (its line reads
``DATAPIXX3/dout0``, its voltage 5.0).

An NI-DAQ digital line's entry (``output: digital``, docs/nidaq-reward.md)
adds ``backend: nidaq_digital``, ``active_level`` and ``rearm_ms`` (its line
reads ``Dev1/port0/line0``; its voltage, which a digital line has none of,
is the config's unused 5.0). So a calibration made on an analog line, or at
the other active level, is not one of that line.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml

from alhazen._atomic import replace_atomically

if TYPE_CHECKING:
    from alhazen.config.models import RewardHwConfig

log = logging.getLogger(__name__)

REWARD_CALIBRATION_SUFFIX = ".reward.yaml"
SCHEMA_VERSION = 1


def reward_calibration_path(rig_path: Path | str) -> Path:
    """Where the reward calibration for this rig config is stored."""
    rig_path = Path(rig_path)
    return rig_path.with_name(rig_path.stem + REWARD_CALIBRATION_SUFFIX)


def load_reward_calibration(rig_path: Path | str) -> dict[str, Any] | None:
    """The stored calibration for this rig, or None when none was measured.

    A file that cannot be read is an error, not "no calibration": a session
    that asks for µL must not quietly run on another rig's numbers or none.
    """
    path = reward_calibration_path(rig_path)
    if not path.exists():
        return None
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict) or data.get("schema_version") != SCHEMA_VERSION:
        raise ValueError(
            f"{path} is not a schema-{SCHEMA_VERSION} reward calibration; measure it again "
            f"(Measure rig, Reward, Juice per pulse)"
        )
    widths = data.get("widths") or {}
    if not isinstance(widths, dict):
        raise ValueError(f"{path}: 'widths' must be a mapping of pulse width to measurement")
    return {"schema_version": SCHEMA_VERSION, "widths": {int(k): v for k, v in widths.items()}}


def ul_per_pulse(
    calibration: dict[str, Any] | None,
    *,
    pulse_ms: int,
    line: str,
    voltage: float,
    identity: Mapping[str, Any] | None = None,
    inter_pulse_ms: int | None = None,
    n_pulses: int | None = None,
) -> dict[str, Any] | None:
    """The measurement for ``pulse_ms`` on this line at this voltage, or None.

    ``inter_pulse_ms``, when given, is the spacing of the train the volume
    is wanted for, and ``n_pulses`` its count: the entry must have been
    measured as that train is delivered (`spacing_match`). Left None,
    spacing is not asked about: for a caller that only lists what was
    measured.

    Exact width only, and only when the line and voltage it was measured on
    are the ones given: anything else is a volume nobody measured.
    ``identity`` (``RewardHwConfig.calibration_identity()``) adds what else
    must match — the gate polarity and the pump's settings; an entry that
    does not carry one of them matches only an identity that says None.
    """
    if not calibration:
        return None
    entry = calibration["widths"].get(int(pulse_ms))
    if not entry:
        return None
    if entry.get("line") != line or float(entry.get("voltage", -1.0)) != float(voltage):
        return None
    for key, value in (identity or {}).items():
        if entry.get(key) != value:
            return None
    if inter_pulse_ms is not None and spacing_refusal(entry, inter_pulse_ms, n_pulses) is not None:
        return None
    return dict(entry)


SPACING_MEASURED = "measured"
SPACING_NOT_RECORDED = "not_recorded"


def spacing_match(
    entry: Mapping[str, Any], inter_pulse_ms: int, n_pulses: int | None = None
) -> tuple[str | None, str | None]:
    """Does a measurement give the volume of this train? Returns
    ``(refusal, spacing)``: why not, in words, or None; and, when it does,
    how the spacing is known: SPACING_MEASURED (the entry was measured as
    this train is delivered) or SPACING_NOT_RECORDED (the entry does not
    say how its pulses were spaced; accepted for files written before the
    spacing was kept, and never called measured at this spacing).

    What a pulse delivers depends on what the line was doing just before
    it: a valve that has not closed, a pump that has not stopped, a column
    of fluid still moving. So a calibration is of a width *at a spacing*,
    and ``ul_per_pulse`` is the average over the trains that were weighed.

    - Separated pulses (a gap above zero): the entry must have been
      measured at that gap. The count may differ: the average is of
      separated pulses, each on a line that had come to rest as far as that
      gap lets it.
    - A zero-gap train of more than one pulse is one continuous opening of
      ``pulse_ms × n_pulses``, not pulses at all. It is given a volume only
      by a zero-gap measurement of that same opening: the same width and
      the same ``pulses_per_train``. Nothing is scaled from the per-pulse
      average: an 80 ms opening weighed as 4 × 20 ms says nothing of a
      40 ms one. ``n_pulses`` None (not known) is refused for the same
      reason.
    - One pulse has no spacing. It is a separated pulse, served by any
      separated-pulse measurement of its width, and by a zero-gap one only
      when that measured single openings (``pulses_per_train: 1``).
    - An entry with no recorded spacing was not measured at any spacing
      this module can name. It serves separated pulses and a single pulse,
      marked SPACING_NOT_RECORDED, and never a continuous train.
    """
    wanted = int(inter_pulse_ms)
    width = entry.get("pulse_ms")
    measured = entry.get("inter_pulse_ms")
    per_train = entry.get("pulses_per_train")
    single = n_pulses == 1
    continuous = wanted == 0 and not single
    if measured is None:
        if continuous:
            return (
                f"the {width} ms calibration does not say how its pulses were spaced, and a "
                f"zero-gap (continuous) train is not what separated pulses measure",
                None,
            )
        return None, SPACING_NOT_RECORDED
    measured = int(measured)
    if continuous:
        if measured != 0:
            return (
                f"the {width} ms calibration was measured with pulses {measured} ms apart, "
                f"and this reward is a zero-gap (continuous) train: one opening of the line, "
                f"whose volume separated pulses do not measure",
                None,
            )
        if n_pulses is None or per_train is None or int(per_train) != int(n_pulses):
            was = (
                f"one continuous opening of {per_train} x {width} ms"
                if per_train is not None
                else "a continuous opening whose pulse count was not recorded"
            )
            now = f"{n_pulses} x {width} ms" if n_pulses is not None else "of a count not known"
            return (
                f"the {width} ms zero-gap calibration measured {was}, and this reward is a "
                f"continuous opening {now}: only the opening that was weighed has a volume, "
                f"and none is worked out from its per-pulse average",
                None,
            )
        return None, SPACING_MEASURED
    if measured == 0:
        if single and per_train is not None and int(per_train) == 1:
            return None, SPACING_MEASURED
        return (
            f"the {width} ms calibration was measured as a zero-gap (continuous) train"
            + (f" of {per_train} pulses" if per_train is not None else "")
            + (
                ", and this reward is a single pulse"
                if single
                else f", and this reward's pulses are {wanted} ms apart"
            ),
            None,
        )
    if single or measured == wanted:
        return None, SPACING_MEASURED
    return (
        f"the {width} ms calibration was measured with pulses {measured} ms apart, and this "
        f"reward's pulses are {wanted} ms apart",
        None,
    )


def spacing_refusal(
    entry: Mapping[str, Any], inter_pulse_ms: int, n_pulses: int | None = None
) -> str | None:
    """`spacing_match`'s refusal alone: why this measurement does not give
    the volume of a train of ``n_pulses`` spaced ``inter_pulse_ms`` apart,
    or None when it does."""
    return spacing_match(entry, inter_pulse_ms, n_pulses)[0]


def ul_per_pulse_on(
    calibration: dict[str, Any] | None,
    *,
    pulse_ms: int,
    hardware: RewardHwConfig,
    inter_pulse_ms: int | None = None,
    n_pulses: int | None = None,
) -> dict[str, Any] | None:
    """``ul_per_pulse`` for a rig's reward line: its line, voltage and
    identity, from its config."""
    return ul_per_pulse(
        calibration,
        pulse_ms=pulse_ms,
        line=hardware.line,
        voltage=hardware.voltage,
        identity=hardware.calibration_identity(),
        inter_pulse_ms=inter_pulse_ms,
        n_pulses=n_pulses,
    )


def record_reward_calibration(rig_path: Path | str, entry: dict[str, Any]) -> Path:
    """Store one width's measurement, keeping the ones it replaces.

    ``entry`` must carry ``pulse_ms``, ``ul_per_pulse``, ``line`` and
    ``voltage``. An earlier measurement of the same width moves into that
    width's ``previous`` list, newest first: a calibration is replaced, never
    lost.
    """
    for key in ("pulse_ms", "ul_per_pulse", "line", "voltage"):
        if key not in entry:
            raise ValueError(f"a reward calibration entry needs {key!r}")
    path = reward_calibration_path(rig_path)
    current = load_reward_calibration(rig_path) or {"widths": {}}
    widths: dict[int, Any] = dict(current["widths"])
    width = int(entry["pulse_ms"])
    old = widths.get(width)
    record = {key: value for key, value in entry.items() if key != "previous"}
    if old:
        earlier = [{k: v for k, v in old.items() if k != "previous"}, *(old.get("previous") or [])]
        record["previous"] = earlier
    widths[width] = record
    body = {
        "schema_version": SCHEMA_VERSION,
        "widths": {str(key): widths[key] for key in sorted(widths)},
    }
    header = (
        "# Reward calibration: µL per pulse, by pulse width, as measured with alhazen's\n"
        "# Measure rig (Reward, Juice per pulse). Written by alhazen; edit only to remove\n"
        "# a measurement that was wrong.\n"
    )
    replace_atomically(path, header + yaml.safe_dump(body, sort_keys=False, allow_unicode=True))
    log.info("reward calibration for %d ms pulses written to %s", width, path)
    return path
