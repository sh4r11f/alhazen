"""Where a measured gamma lives, how a session finds it, and how one is fitted.

`alhazen calibrate gamma` fits the display's luminance response and writes it
beside the rig config it belongs to. This is the other half of that loop: the
file's location and its reader, in the config layer, so the session builder
can apply a stored correction without reaching up into the CLI.

Beside the rig config and named after it, because a gamma table is a property
of one physical monitor: following the wrong one is worse than having none.
"""

from __future__ import annotations

import csv
import hashlib
import logging
import math
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import yaml

from alhazen._atomic import replace_atomically
from alhazen.errors import ConfigError

log = logging.getLogger(__name__)

GAMMA_FILENAME_SUFFIX = "_gamma.yaml"

# The three guns, in the order a ramp takes them, and the file's key for each
# gun's own exponent (``gamma_r`` ...). A file with none of them has the one
# exponent ``gamma`` for all three, as every file had before.
GUNS = ("r", "g", "b")
GREY = "grey"
_GUN_NAMES = {
    "": GREY,
    "grey": GREY,
    "gray": GREY,
    "w": GREY,
    "white": GREY,
    "all": GREY,
    "r": "r",
    "red": "r",
    "g": "g",
    "green": "g",
    "b": "b",
    "blue": "b",
}

# What a luminance measurement was shown through, as its report records it
# (``detail.ramp.through``): the identity ramp, which is what a fit is made
# from, or the stored correction, which is a verification and never a fit.
THROUGH_IDENTITY = "identity"
THROUGH_CORRECTION = "correction"

# How far from 1 the exponent left over through a correction may be for the
# verification to pass.
VERIFY_TOLERANCE = 0.05


def gamma_path(rig_path: Path | str) -> Path:
    """Where a fit for this rig config is stored."""
    rig_path = Path(rig_path)
    return rig_path.with_name(rig_path.stem + GAMMA_FILENAME_SUFFIX)


def write_gamma(rig_path: Path | str, fit: dict[str, float]) -> Path:
    path = gamma_path(rig_path)
    replace_atomically(path, yaml.safe_dump({"schema_version": 1, **fit}, sort_keys=False))
    log.info("gamma fit written to %s", path)
    return path


def load_gamma(rig_path: Path | str) -> dict[str, float] | None:
    """The stored fit for this rig, if one has been measured."""
    path = gamma_path(rig_path)
    if not path.exists():
        return None
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return {key: float(value) for key, value in data.items() if key != "schema_version"}


def exponents(fit: Mapping[str, float]) -> float | tuple[float, float, float]:
    """What a stored fit says to apply: one exponent, or one per gun when the
    file has all three (``gamma_r``, ``gamma_g``, ``gamma_b``). Refused when a
    value is not a positive finite number, or when only some guns are there."""
    per_gun = [fit.get(f"gamma_{gun}") for gun in GUNS]
    given = [value for value in per_gun if value is not None]
    if given and len(given) != len(GUNS):
        raise ConfigError(
            "a gamma file with one exponent per gun needs all of gamma_r, gamma_g and gamma_b"
        )
    values: list[float | None] = [*given] if given else [fit.get("gamma")]
    for value in values:
        if value is None or not math.isfinite(value) or value <= 0:
            raise ConfigError(f"a gamma exponent must be a positive number, got {value!r}")
    if given:
        return (float(given[0]), float(given[1]), float(given[2]))
    return float(fit["gamma"])


def format_fit(fit: Mapping[str, float]) -> str:
    """A fit's exponent for a person: ``2.200``, or ``2.100/2.200/2.300``
    (r/g/b) when it has one per gun."""
    values = exponents(fit)
    if isinstance(values, float):
        return f"{values:.3f}"
    return "/".join(f"{value:.3f}" for value in values) + " (r/g/b)"


@dataclass(frozen=True)
class StoredGamma:
    """One gamma file as it was read: where, its hash, and what it says."""

    path: Path
    sha256: str
    fit: dict[str, float]

    @property
    def exponents(self) -> float | tuple[float, float, float]:
        try:
            return exponents(self.fit)
        except ConfigError as error:
            raise ConfigError(f"{self.path.name}: {error}") from error


def find_gamma(*beside: Path | str | None) -> StoredGamma | None:
    """The gamma file of the first of these rig files that has one, read once
    so that the hash is of the bytes the values came from. More than one place
    because a shared rig's file is inside alhazen's installation and its
    gamma is kept beside the experiment's file of that name
    (config.rigs.local_rig_file)."""
    for rig_path in beside:
        if rig_path is None:
            continue
        path = gamma_path(rig_path)
        if not path.is_file():
            continue
        raw = path.read_bytes()
        try:
            data = yaml.safe_load(raw.decode("utf-8")) or {}
            fit = {key: float(value) for key, value in data.items() if key != "schema_version"}
        except (yaml.YAMLError, UnicodeDecodeError, AttributeError, TypeError, ValueError) as e:
            raise ConfigError(f"{path.name} cannot be read as a gamma file: {e}") from e
        return StoredGamma(path, hashlib.sha256(raw).hexdigest(), fit)
    return None


def _as_list(value: Any) -> list[float] | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return [float(value)] * 3
    return [float(v) for v in value]


def apply_stored_gamma(display: Any, *beside: Path | str | None) -> dict[str, Any]:
    """Apply the rig's stored gamma to an open display, and say what was done
    as session.json records it (``display.gamma``).

    With no file nothing is set and nothing is logged above DEBUG: a rig that
    has never been calibrated runs as it always did, on whatever ramp the
    window opened with. What the window reported as its gamma when it opened
    is recorded as ``inherited`` when the display can say (a monitor
    registered with PsychoPy carries a gamma the window takes up by itself).
    The file is named, never its folder.
    """
    inherited = _as_list(getattr(display, "inherited_gamma", None))
    stored = find_gamma(*beside)
    if stored is None:
        log.debug("no gamma file beside the rig config: the display's ramp is left as it opened")
        return {
            "applied": False,
            "source": None,
            "file": None,
            "sha256": None,
            "exponent": None,
            "per_gun": False,
            "inherited": inherited,
        }
    values = stored.exponents
    log.info("applying stored gamma %s from %s", _as_list(values), stored.path)
    display.set_gamma(values)
    return {
        "applied": True,
        "source": "gamma file",
        "file": stored.path.name,
        "sha256": stored.sha256,
        "exponent": _as_list(values),
        "per_gun": not isinstance(values, float),
        "fit": dict(stored.fit),
        "inherited": inherited,
    }


def open_on_identity_ramp(display: Any) -> bool:
    """Put a measure-mode window on the identity ramp, whatever gamma the
    monitor's registration or the rig's gamma file would give a session: a
    luminance ramp read through a correction fits an exponent near 1, and
    storing that would undo the correction.

    False, with a warning and the window left as it opened, when the display
    cannot take a ramp: the other measurements do not depend on it, and the
    luminance job sets the ramp it reads through itself and fails if it cannot.
    """
    try:
        display.set_gamma(1.0)
    except Exception as error:
        log.warning("the identity gamma ramp could not be set for measuring: %s", error)
        return False
    return True


# The photometer CSV reader and the fit live here, in the config layer, beside
# the file they produce: `alhazen calibrate gamma` (cli) and measure mode's
# luminance job (modes) both need them, and modes may not import the cli.
# alhazen.cli.calibrate re-exports both names, where they have always been.


def read_measurements(path: Path | str) -> tuple[np.ndarray, np.ndarray]:
    """Read a photometer CSV: ``level,luminance`` per row.

    ``level`` is what was displayed (0–1 or 0–255) and ``luminance`` what the
    meter read (any unit — only the shape of the curve matters). The grey
    ramp of a file that also has a ``gun`` column
    (:func:`read_measurements_by_gun`).
    """
    by_gun = read_measurements_by_gun(path)
    if GREY not in by_gun:
        raise ConfigError(
            f"{path} has one ramp per gun and no grey ramp; fit it with fit_measurements"
        )
    return by_gun[GREY]


def _split_by_gun(
    path: Path, levels: list[float], luminances: list[float], guns: list[str]
) -> dict[str, tuple[np.ndarray, np.ndarray]]:
    rows: dict[str, tuple[list[float], list[float]]] = {}
    for level, luminance, gun in zip(levels, luminances, guns, strict=True):
        name = _GUN_NAMES.get(gun.strip().lower())
        if name is None:
            raise ConfigError(f"{path}: gun {gun!r} is not one of grey, r, g, b")
        kept = rows.setdefault(name, ([], []))
        kept[0].append(level)
        kept[1].append(luminance)
    out = {}
    for name, (gun_levels, gun_luminances) in rows.items():
        if len(gun_levels) < 3:
            what = "measurements" if name == GREY else f"measurements of gun {name}"
            raise ConfigError(
                f"{path} has {len(gun_levels)} {what}; a gamma fit needs at least 3 "
                f"(and is worth doing with 10 or more)"
            )
        values = np.asarray(gun_levels, dtype=float)
        # Levels given in 0-255 are normalised, so either convention works.
        if values.max() > 1.0:
            values = values / 255.0
        out[name] = (values, np.asarray(gun_luminances, dtype=float))
    if not out:
        raise ConfigError(
            f"{path} has 0 measurements; a gamma fit needs at least 3 "
            f"(and is worth doing with 10 or more)"
        )
    return out


def read_measurements_by_gun(path: Path | str) -> dict[str, tuple[np.ndarray, np.ndarray]]:
    """A photometer CSV as one ramp per gun: ``level,luminance`` with an
    optional ``gun`` column (``r``, ``g``, ``b``; empty or ``grey`` for the
    grey ramp every file had before). Keys are ``grey``, ``r``, ``g``, ``b``."""
    path = Path(path)
    if not path.exists():
        raise ConfigError(f"measurements file not found: {path}")
    levels: list[float] = []
    luminances: list[float] = []
    guns: list[str] = []
    with path.open(encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        if reader.fieldnames is None or not {"level", "luminance"} <= set(reader.fieldnames):
            raise ConfigError(
                f"{path} needs 'level' and 'luminance' columns; found {reader.fieldnames}"
            )
        for row in reader:
            levels.append(float(row["level"]))
            luminances.append(float(row["luminance"]))
            guns.append(row.get("gun") or "")
    return _split_by_gun(path, levels, luminances, guns)


def fit_guns(ramps: Mapping[str, tuple[np.ndarray, np.ndarray]]) -> dict[str, float]:
    """The fit of what was measured: one exponent per gun when all three guns
    have a ramp, else the grey ramp's one exponent (:func:`fit_gamma`).

    A per-gun fit keeps ``gamma`` too, as the mean of the three, so a reader
    that knows only that key still gets a sensible single value.
    """
    measured = [gun for gun in GUNS if gun in ramps]
    if not measured:
        if GREY not in ramps:
            raise ConfigError("no luminance ramp to fit")
        return fit_gamma(*ramps[GREY])
    if len(measured) != len(GUNS):
        missing = ", ".join(gun for gun in GUNS if gun not in ramps)
        raise ConfigError(f"a per-gun gamma needs a ramp of each gun; missing: {missing}")
    fits = {gun: fit_gamma(*ramps[gun]) for gun in GUNS}
    out: dict[str, float] = {
        "gamma": float(np.mean([fits[gun]["gamma"] for gun in GUNS])),
    }
    for gun in GUNS:
        out[f"gamma_{gun}"] = fits[gun]["gamma"]
    out["min_luminance"] = min(fits[gun]["min_luminance"] for gun in GUNS)
    out["max_luminance"] = max(fits[gun]["max_luminance"] for gun in GUNS)
    out["n_measurements"] = int(sum(fits[gun]["n_measurements"] for gun in GUNS))
    out["residual_rms"] = max(fits[gun]["residual_rms"] for gun in GUNS)
    return out


def fit_measurements(path: Path | str) -> dict[str, float]:
    """Read a photometer CSV and fit it: per gun when it has the three guns'
    ramps, the grey ramp otherwise."""
    return fit_guns(read_measurements_by_gun(path))


def fit_gamma(levels: np.ndarray, luminances: np.ndarray) -> dict[str, float]:
    """Fit ``luminance = min + (max - min) · level**gamma``.

    Fitted in log space, which turns the power law into a straight line and
    makes the fit a least-squares problem rather than an optimisation that
    could fail to converge on a rig with an experimenter waiting.
    """
    minimum = float(luminances.min())
    maximum = float(luminances.max())
    if maximum <= minimum:
        raise ConfigError(
            "the measured luminances do not increase — check that the meter was "
            "reading the patch and that the levels were displayed in order"
        )
    normalized = (luminances - minimum) / (maximum - minimum)
    # Endpoints carry no information about the exponent (they are 0 and 1 by
    # construction) and log(0) is undefined, so they are excluded.
    usable = (levels > 0) & (normalized > 0) & (levels < 1) & (normalized < 1)
    if usable.sum() < 2:
        raise ConfigError(
            "not enough intermediate measurements to fit a gamma: measure some levels "
            "between black and white"
        )
    gamma, _intercept = np.polyfit(np.log(levels[usable]), np.log(normalized[usable]), 1)
    residuals = normalized[usable] - levels[usable] ** gamma
    return {
        "gamma": float(gamma),
        "min_luminance": minimum,
        "max_luminance": maximum,
        "n_measurements": int(len(levels)),
        "residual_rms": float(np.sqrt(np.mean(residuals**2))),
    }
