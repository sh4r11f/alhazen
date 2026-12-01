"""Reading Kilosort output: spike times, and which unit each belongs to.

Kilosort writes a directory of numpy arrays. Three of them matter here:
``spike_times.npy`` (in samples), ``spike_clusters.npy`` (which unit), and
``cluster_group.tsv`` (a label per unit: see below for whose).

Whose label it is. Kilosort itself labels every cluster ``good`` or ``mua``
by an automatic criterion (refractory-period contamination) and writes that
to ``cluster_KSLabel.tsv``; it also writes the same labels as the starting
``cluster_group.tsv``. Only when someone curates the sort in phy is
``cluster_group.tsv`` rewritten with their decisions (``good``, ``mua``,
``noise``). So a ``good`` in ``cluster_group.tsv`` is a human's judgement
only where it differs from, or was saved over, Kilosort's own; in a sort
nobody has opened it is Kilosort's automatic label and no one has looked at
the unit. ``SpikeData.label_source`` says which this reader could tell.

Sample indices become seconds through the recording's own sample rate — read
from the meta, never assumed, for the same reason as everywhere else in this
package: the nominal rate is not the real one.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from alhazen.errors import DataError

log = logging.getLogger(__name__)

# What the labels mean. "good" is a cluster labelled a single unit, by
# Kilosort's automatic contamination criterion or by a curator in phy (see
# the module docstring: the file alone does not always say which); "mua" is
# multi-unit activity; "noise", a curator's label only, is not a unit at all.
GOOD_LABELS = {"good"}

# Where the labels in ``cluster_groups`` came from, as far as the files say.
LABELS_CURATED = "curated"  # cluster_group differs from Kilosort's own labels
LABELS_AUTOMATIC_OR_UNCHANGED = "kilosort_automatic_or_unchanged"  # identical to KSLabel
LABELS_UNKNOWN_ORIGIN = "unknown"  # cluster_group with no KSLabel to compare
LABELS_KILOSORT = "kilosort_automatic"  # only cluster_KSLabel exists
LABELS_NONE = "none"


@dataclass
class SpikeData:
    """Sorted spikes, in recording-clock seconds."""

    times_s: np.ndarray
    clusters: np.ndarray
    cluster_groups: dict[int, str]
    # Whose labels ``cluster_groups`` holds, as far as the files say: one of
    # the LABELS_* values above.
    label_source: str = LABELS_UNKNOWN_ORIGIN

    @property
    def unit_ids(self) -> list[int]:
        return sorted(int(unit) for unit in np.unique(self.clusters))

    def good_units(self) -> list[int]:
        """Units labelled good in ``cluster_group``. Whether a person or
        Kilosort's automatic criterion gave the label is ``label_source``: in
        a sort nobody curated these are Kilosort's own "good", unreviewed. A
        sort with no group file has none, and saying so is better than
        quietly treating every cluster as a unit."""
        return sorted(
            unit for unit in self.unit_ids if self.cluster_groups.get(unit) in GOOD_LABELS
        )

    def times_of(self, unit: int) -> np.ndarray:
        """One unit's spike times."""
        return self.times_s[self.clusters == unit]


def read_kilosort(sort_dir: Path | str, sample_rate_hz: float) -> SpikeData:
    """Read a Kilosort output directory."""
    sort_dir = Path(sort_dir)
    times_path = sort_dir / "spike_times.npy"
    clusters_path = sort_dir / "spike_clusters.npy"
    for path in (times_path, clusters_path):
        if not path.exists():
            raise DataError(
                f"{path.name} is missing from {sort_dir} — this is not a Kilosort output "
                f"directory, or the sort did not finish"
            )
    if sample_rate_hz <= 0:
        raise DataError(f"sample rate must be positive, got {sample_rate_hz}")

    # Kilosort stores sample indices, sometimes as an (n, 1) column.
    samples = np.load(times_path).astype(np.int64).ravel()
    clusters = np.load(clusters_path).astype(np.int64).ravel()
    if samples.shape != clusters.shape:
        raise DataError(
            f"{sort_dir} has {samples.size} spike times but {clusters.size} cluster "
            f"assignments — the sort output is inconsistent"
        )

    groups, label_source = _read_cluster_groups(sort_dir)
    log.info(
        "%s: %d spikes, %d clusters (%d labelled good; labels: %s)",
        sort_dir.name,
        samples.size,
        len(np.unique(clusters)),
        sum(1 for label in groups.values() if label in GOOD_LABELS),
        label_source,
    )
    return SpikeData(
        times_s=samples.astype(float) / sample_rate_hz,
        clusters=clusters,
        cluster_groups=groups,
        label_source=label_source,
    )


def _read_labels(path: Path) -> dict[int, str]:
    labels: dict[int, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines()[1:]:  # skip the header
        fields = line.replace(",", "\t").split("\t")
        if len(fields) < 2:
            continue
        try:
            labels[int(fields[0])] = fields[1].strip()
        except ValueError:
            continue
    return labels


def _read_cluster_groups(sort_dir: Path) -> tuple[dict[int, str], str]:
    """The label of each cluster, and whose labels they are (LABELS_*).

    Both group filenames Kilosort/phy have used are accepted, newest first.
    ``cluster_group`` starts as a copy of Kilosort's automatic labels
    (``cluster_KSLabel.tsv``) and is rewritten when someone curates in phy,
    so the two are compared: different means curated; identical means
    nobody changed a label (uncurated, or curated and agreed throughout:
    the files cannot say which). With no group file the sort carries no
    group labels and ``good_units()`` is empty, as before; Kilosort's own
    labels are then reported as the source without being used as groups.
    """
    automatic_path = sort_dir / "cluster_KSLabel.tsv"
    automatic = _read_labels(automatic_path) if automatic_path.exists() else None
    for name in ("cluster_group.tsv", "cluster_groups.csv"):
        path = sort_dir / name
        if not path.exists():
            continue
        groups = _read_labels(path)
        if automatic is None:
            return groups, LABELS_UNKNOWN_ORIGIN
        if groups == automatic:
            log.info(
                "%s: cluster_group is identical to Kilosort's automatic labels — 'good' "
                "here is Kilosort's criterion unless a curator agreed with all of them",
                sort_dir.name,
            )
            return groups, LABELS_AUTOMATIC_OR_UNCHANGED
        return groups, LABELS_CURATED
    log.info("%s has no cluster group file — this sort has not been curated", sort_dir.name)
    return {}, LABELS_KILOSORT if automatic else LABELS_NONE
