"""BalancedFactors: the task's other factors under an adaptive scheduler.

An adaptive scheduler chooses one parameter (and the level it interleaves
over) and knows nothing of the rest of the task's conditions: which side
the target is on, which of two stimuli is shown. This wraps one and serves
those other factors beside what it chose, each combination once in a
shuffled pass before any comes again, so they stay balanced over the
session and within each interleaved level.

A trial that did not complete keeps its combination: it is served again
with the adaptive scheduler's retry, and does not use up a place in the
pass.
"""

from __future__ import annotations

from typing import Any

import numpy as np

from alhazen.core.engine import TrialResult
from alhazen.paradigms.base import Condition, TrialSource


class BalancedFactors:
    """``inner``'s conditions, each with one of ``cells`` added.

    ``cells`` are the combinations of the other factors, as dicts. With
    ``by``, ``cells_by_level`` maps each level of that condition key (as the
    inner scheduler serves it) to its own combinations, and each level
    keeps its own pass.
    """

    def __init__(
        self,
        inner: TrialSource,
        cells: list[dict[str, Any]] | None = None,
        rng: np.random.Generator | None = None,
        *,
        by: str | None = None,
        cells_by_level: dict[Any, list[dict[str, Any]]] | None = None,
    ) -> None:
        if rng is None:
            raise ValueError("BalancedFactors requires the injected scheduler rng")
        if (by is None) != (cells_by_level is None):
            raise ValueError("give by and cells_by_level together, or neither")
        if by is None and not cells:
            raise ValueError("BalancedFactors needs at least one combination of factors")
        if cells_by_level is not None and not all(cells_by_level.values()):
            raise ValueError("every level needs at least one combination of factors")
        self._inner = inner
        self._rng = rng
        self._by = by
        self._cells: dict[Any, list[dict[str, Any]]] = (
            {level: list(c) for level, c in cells_by_level.items()}
            if cells_by_level is not None
            else {None: list(cells or [])}
        )
        # What is left of each level's current pass, and the combination a
        # non-completed trial of that level is owed again.
        self._deck: dict[Any, list[dict[str, Any]]] = {level: [] for level in self._cells}
        self._owed: dict[Any, dict[str, Any]] = {}
        self._served: tuple[Condition, Condition, Any, dict[str, Any]] | None = None
        self._counts: dict[tuple, int] = {}

    def _level(self, condition: Condition) -> Any:
        if self._by is None:
            return None
        level = condition.params.get(self._by)
        if level not in self._cells:
            raise ValueError(
                f"the scheduler served {self._by}={level!r}, which has no combination of "
                f"factors ({list(self._cells)!r})"
            )
        return level

    def next(self) -> Condition | None:
        condition = self._inner.next()
        if condition is None:
            return None
        level = self._level(condition)
        cell = self._owed.pop(level, None)
        if cell is None:
            if not self._deck[level]:
                cells = self._cells[level]
                self._deck[level] = [cells[i] for i in self._rng.permutation(len(cells))]
            cell = self._deck[level].pop(0)
        # The adaptive scheduler's own values win over a factor of the same
        # name: they are what it is titrating.
        handed = Condition({**cell, **condition.params})
        self._served = (handed, condition, level, cell)
        return handed

    def record(self, condition: Condition, result: TrialResult) -> None:
        inner = condition
        if self._served is not None and self._served[0] is condition:
            _, inner, level, cell = self._served
            if result.outcome.completed:
                key = (level, tuple(sorted(cell.items())))
                self._counts[key] = self._counts.get(key, 0) + 1
            else:
                self._owed[level] = cell
        self._inner.record(inner, result)

    def factor_counts(self) -> list[dict[str, Any]]:
        """Completed trials for each combination (and level): the table that
        shows the factors ended balanced."""
        rows = []
        for level, cells in self._cells.items():
            for cell in cells:
                key = (level, tuple(sorted(cell.items())))
                row = dict(cell) if self._by is None else {self._by: level, **cell}
                rows.append({**row, "n_completed": self._counts.get(key, 0)})
        return rows

    def row_state(self) -> dict[str, Any]:
        state = getattr(self._inner, "row_state", None)
        return dict(state()) if callable(state) else {}

    def plan_key(self) -> Any:
        key = getattr(self._inner, "plan_key", None)
        return key() if callable(key) else None

    def summary(self) -> Any | None:
        return self._inner.summary()

    def __getattr__(self, name: str) -> Any:
        # Anything else (a staircase's value, whether it is finished) is the
        # adaptive scheduler's own.
        if name.startswith("__") or name == "_inner":
            raise AttributeError(name)
        return getattr(self._inner, name)
