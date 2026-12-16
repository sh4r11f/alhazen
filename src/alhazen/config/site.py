"""The recording site of a session: where the receptive field is today.

A recording session has a receptive-field centre and size that change from
day to day and that tasks need (where to draw, how large). ``Site`` is that
record: optional, session-level, entered at launch (``--site-*`` on the
command line, the Run page's Site fields) and written to session.json and
the config snapshot when given. A session without one writes neither key.

Coordinates are degrees of visual angle in the centred frame the rest of the
framework uses: x grows right, y grows up, (0, 0) is the screen centre.
"""

from __future__ import annotations

import math
import re
from typing import Any, Literal

from pydantic import field_validator, model_validator

from alhazen.config.models import Model

SITE_TEXT_LIMIT = 500
SITE_AREA_LIMIT = 80
# How to give a site, for every message that refuses a session without one.
SITE_HOW = (
    "give one at launch: --site-rf-center X Y --site-rf-size DIAMETER (degrees; x right, "
    "y up, from the screen centre), or --site-rfmap FILE --site-rf-size DIAMETER, or "
    "--site-last to confirm this subject's last site; on the dashboard, the Site fields "
    "of the Run page"
)
_SHA256 = re.compile(r"^[0-9a-f]{64}$")


class SiteSource(Model):
    """Where a site's centre came from: the operator's own entry, or an
    RF-map result file, named by the path it was read from and its SHA-256
    (``alhazen.neural.rf_site``), with the channel whose map was used (None:
    all channels pooled)."""

    kind: Literal["operator", "rfmap"] = "operator"
    path: str | None = None
    sha256: str | None = None
    channel: int | None = None

    @model_validator(mode="after")
    def _valid(self) -> SiteSource:
        if self.kind == "operator":
            if self.path is not None or self.sha256 is not None or self.channel is not None:
                raise ValueError("an operator's site names no file, checksum or channel")
            return self
        if not self.path or self.sha256 is None or not _SHA256.fullmatch(self.sha256):
            raise ValueError(
                "a site read from an RF-map result records the file's path and its SHA-256"
            )
        if self.channel is not None and self.channel < 0:
            raise ValueError("the RF-map channel must be 0 or more")
        return self


class Site(Model):
    """One session's recording site.

    ``rf_center_dva`` is the receptive field's centre (x right, y up,
    centred frame), ``rf_size_dva`` its diameter. ``area`` and ``note`` are
    free text. ``source`` says where the centre came from.
    """

    rf_center_dva: tuple[float, float]
    rf_size_dva: float
    area: str = ""
    note: str = ""
    source: SiteSource = SiteSource()

    @field_validator("area", "note")
    @classmethod
    def _one_block_of_text(cls, value: str) -> str:
        text = value.strip()
        if any(ord(ch) < 32 and ch not in "\n\t" for ch in text) or "\x7f" in text:
            raise ValueError("site text cannot hold control characters")
        return text

    @model_validator(mode="after")
    def _valid(self) -> Site:
        if not all(math.isfinite(v) for v in self.rf_center_dva):
            raise ValueError("the site's rf_center_dva must be two finite numbers (x, y)")
        if not math.isfinite(self.rf_size_dva) or self.rf_size_dva <= 0:
            raise ValueError("the site's rf_size_dva (a diameter) must be greater than 0")
        if len(self.area) > SITE_AREA_LIMIT or "\n" in self.area:
            raise ValueError(f"the site's area is one line of at most {SITE_AREA_LIMIT} characters")
        if len(self.note) > SITE_TEXT_LIMIT:
            raise ValueError(f"the site's note is at most {SITE_TEXT_LIMIT} characters")
        return self

    def as_json(self) -> dict[str, Any]:
        """The record as session.json, the snapshot and the launch keep it."""
        return {
            "rf_center_dva": [float(self.rf_center_dva[0]), float(self.rf_center_dva[1])],
            "rf_size_dva": float(self.rf_size_dva),
            "area": self.area,
            "note": self.note,
            "source": (
                "operator"
                if self.source.kind == "operator"
                else {
                    "rfmap": self.source.path,
                    "sha256": self.source.sha256,
                    "channel": self.source.channel,
                }
            ),
        }

    @classmethod
    def from_json(cls, record: Any) -> Site:
        """A site as ``as_json`` wrote it; ValueError for anything else."""
        if not isinstance(record, dict):
            raise ValueError("a site record is a mapping")
        source = record.get("source", "operator")
        if isinstance(source, dict):
            source = {
                "kind": "rfmap",
                "path": source.get("rfmap"),
                "sha256": source.get("sha256"),
                "channel": source.get("channel"),
            }
        elif source == "operator":
            source = {"kind": "operator"}
        else:
            raise ValueError(f"a site's source is 'operator' or an RF-map record, not {source!r}")
        try:
            return cls.model_validate({**record, "source": source})
        except ValueError as e:
            raise ValueError(f"not a site record: {e}") from e

    def describe(self) -> str:
        """One line for a console, a log and a history row."""
        x, y = self.rf_center_dva
        parts = [f"RF centre ({x:g}, {y:g}) dva, diameter {self.rf_size_dva:g} dva"]
        if self.area:
            parts.append(f"area {self.area}")
        if self.source.kind == "rfmap":
            parts.append(f"centre from {self.source.path}")
        if self.note:
            parts.append(f"note: {self.note}")
        return "; ".join(parts)
