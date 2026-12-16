"""Fixed-plan item spacing and retry placement."""

from __future__ import annotations

import re
from collections import Counter, defaultdict, deque
from collections.abc import Callable, Iterable, Iterator, Sequence
from itertools import chain, islice, pairwise
from typing import TYPE_CHECKING, TypeVar

import numpy as np

if TYPE_CHECKING:
    from alhazen.paradigms.base import Condition

ItemKeys = str | Sequence[str] | Callable[["Condition"], Iterable[str]]
Items = frozenset[str]
T = TypeVar("T")


def condition_keys(keys: str | Sequence[str]) -> tuple[str, ...]:
    names = (keys,) if isinstance(keys, str) else tuple(keys)
    if not names or any(not isinstance(name, str) or not name for name in names):
        raise ValueError("item_keys must name one or more non-empty condition keys")
    if len(set(names)) != len(names):
        raise ValueError("item_keys must not contain duplicate condition keys")
    return names


def item_reader(keys: ItemKeys) -> Callable[[Condition], Items]:
    if callable(keys):
        read = keys
    else:
        names = condition_keys(keys)

        def read(condition: Condition) -> Iterable[str]:
            for name in names:
                if name not in condition.params:
                    raise ValueError(f"item_keys names missing condition key {name!r}")
                yield condition.params[name]

    def items(condition: Condition) -> Items:
        values = read(condition)
        try:
            values = (values,) if isinstance(values, str) else tuple(values)
        except TypeError as error:
            raise ValueError("item_keys callable must return an iterable of item IDs") from error
        if any(
            not isinstance(item, str) or not re.fullmatch(r"[A-Za-z0-9_.:/-]+", item)
            for item in values
        ):
            raise ValueError("item_keys must resolve to string item IDs matching [A-Za-z0-9_.:/-]+")
        return frozenset(values)

    return items


def spaced_order(
    segments: Sequence[tuple[list[T], np.random.Generator | None]],
    items: Callable[[T], Items],
    distance: int,
) -> tuple[list[T], bool]:
    # A fixed segment is a run of one-entry groups: no search may reorder it.
    groups: list[dict[Items, list[T]]] = []
    rngs: list[np.random.Generator | None] = []
    initial: list[T] = []
    for entries, rng in segments:
        if not entries:
            continue
        ordered = entries if rng is None else [entries[i] for i in rng.permutation(len(entries))]
        initial.extend(ordered)
        if distance == 1:
            continue
        for part in ([x] for x in ordered) if rng is None else (ordered,):
            group: dict[Items, list[T]] = defaultdict(list)
            for entry in part:
                group[items(entry)].append(entry)
            groups.append(group)
            rngs.append(rng)

    if distance == 1:
        return initial, False

    size = len(initial)
    last: dict[str, int] = {}
    witnessed: int | None = None
    occurrences: Counter[str] = Counter()
    for i, trial in enumerate(initial):
        used = items(trial)
        occurrences.update(used)
        for item in used:
            if item in last:
                gap = i - last[item]
                witnessed = gap if witnessed is None else min(witnessed, gap)
            last[item] = i
    if witnessed is None or witnessed >= distance:
        return initial, False

    if not any(rng is not None for rng in rngs):
        upper, proof = witnessed, "the fixed order attains this distance"
    else:
        upper, proof = _count_bound(groups, occurrences, size)
        if distance > upper and _cyclic_order(groups, rngs, upper) is not None:
            witnessed = max(witnessed, upper)

    budget = _SearchBudget()
    exhausted = False
    if distance <= upper:
        result = None
        tight = distance >= upper - 1
        for attempt in range(_GREEDY_ATTEMPTS):
            result, exhausted = _find_order(
                groups,
                rngs,
                distance,
                budget,
                greedy=True,
                prioritize_counts=tight and attempt % 2 == 0,
            )
            if result is not None or exhausted:
                break
        if result is None and not exhausted:
            result, exhausted = _find_order(groups, rngs, distance, budget, prioritize_counts=tight)
        if result is not None:
            buckets = [[deque(v) for v in group.values()] for group in groups]
            return [buckets[g][i].popleft() for g, i in result], False
        if exhausted:
            if distance >= upper - _FALLBACK_MARGIN:
                cyclic = _cyclic_order(groups, rngs, distance)
                if cyclic is not None:
                    return cyclic, True
        else:
            upper, proof = distance - 1, "bounded search ruled out the requested distance"

    # Only try to close the interval for small plans already proven
    # infeasible. Diagnostics share the original work budget.
    if not exhausted and witnessed < upper and size <= _EXACT_DIAGNOSTIC_SIZE:
        while witnessed < upper:
            middle = (witnessed + upper + 1) // 2
            result, limited = _find_order(groups, [None] * len(groups), middle, budget)
            if limited:
                break
            if result is None:
                upper, proof = middle - 1, f"bounded search ruled out distance {middle}"
            else:
                witnessed = middle

    if len(occurrences) <= 20:
        counts_text = str(dict(sorted(occurrences.items())))
    else:
        frequencies = Counter(occurrences.values())
        counts_text = f"frequency distribution (trials: number of items) {dict(frequencies)}"
    status = "search budget exhausted (not proven infeasible)" if exhausted else "proven infeasible"
    feasible = (
        f"largest feasible distance is {witnessed}"
        if witnessed == upper
        else f"verified feasible distance is at least {witnessed}"
    )
    raise ValueError(
        f"min_item_distance={distance} is {status} for {size} trials and "
        f"{len(occurrences)} items; trials per item: {counts_text}; "
        f"{feasible}; proven upper bound is {upper} ({proof})"
    )


_EXACT_DIAGNOSTIC_SIZE = 40
_SEARCH_WORK = 320_000
_GREEDY_ATTEMPTS = 5
_FALLBACK_MARGIN = 3


class _SearchBudget:
    def __init__(self) -> None:
        self.left = _SEARCH_WORK

    def spend(self, work: int) -> bool:
        self.left -= work
        return self.left >= 0


def _count_bound(
    groups: Sequence[dict[Items, list[T]]], occurrences: Counter[str], size: int
) -> tuple[int, str]:
    def bound(counts: Counter[str], length: int) -> tuple[int, str]:
        count = max(counts.values(), default=0)
        if count <= 1:
            return size, ""
        return (
            (length - 1) // (count - 1),
            f"{count} occurrences need (c-1)*distance + 1 slots in a span of {length} trials",
        )

    strongest = bound(occurrences, size)
    for group in groups:
        local: Counter[str] = Counter()
        for used, entries in group.items():
            for item in used:
                local[item] += len(entries)
        candidate = bound(local, sum(map(len, group.values())))
        if candidate[0] < strongest[0]:
            strongest = candidate
    return strongest


def _cyclic_order(
    groups: Sequence[dict[Items, list[T]]],
    rngs: Sequence[np.random.Generator | None],
    distance: int,
) -> list[T] | None:
    # In equal-count single-item groups with identical item sets, one slot
    # per item per round is always feasible up to the round length.
    keys = list(groups[0])
    width = len(keys)
    first_rng = rngs[0]
    if (
        first_rng is None
        or distance > width
        or any(len(key) != 1 for key in keys)
        or any(
            rng is None
            or group.keys() != groups[0].keys()
            or len({len(entries) for entries in group.values()}) != 1
            for group, rng in zip(groups, rngs, strict=True)
        )
    ):
        return None
    keys = [keys[i] for i in first_rng.permutation(width)]
    # Across adjacent rounds, shuffling a chunk of width W moves the same
    # item at most W-1 slots earlier: width-(W-1) is still at least distance.
    chunk_size = width - distance + 1
    chunks = [keys[i : i + chunk_size] for i in range(0, width, chunk_size)]
    order: list[T] = []
    for group, rng in zip(groups, rngs, strict=True):
        assert rng is not None
        for repeat in range(len(group[keys[0]])):
            for chunk in chunks:
                order.extend(group[chunk[i]][repeat] for i in rng.permutation(len(chunk)))
    return order


def _find_order(
    groups: Sequence[dict[Items, list[T]]],
    rngs: list[np.random.Generator | None],
    distance: int,
    budget: _SearchBudget,
    *,
    greedy: bool = False,
    prioritize_counts: bool = False,
) -> tuple[list[tuple[int, int]] | None, bool]:
    item_sets = [list(group) for group in groups]
    left = [[len(entries) for entries in group.values()] for group in groups]
    slots: list[int] = []
    ends: list[int] = []
    for g, multiplicities in enumerate(left):
        slots.extend([g] * sum(multiplicities))
        ends.append(len(slots) - 1)
    path: list[tuple[int, int]] = []
    # There is no memo table. The only retained search state is on the
    # current path; every expansion charges for the entire candidate scan
    # and every element it can retain before allocating its choices.
    active: dict[str, int] = {}
    choices: list[Iterator[int]] = []
    group_cost = [1 + len(group) + sum(map(len, group)) for group in item_sets]
    pressures: list[Counter[str]] = []
    for group in groups:
        remaining: Counter[str] = Counter()
        for used, entries in group.items():
            for item in used:
                remaining[item] += len(entries)
        pressures.append(remaining)
    while len(path) < len(slots):
        depth = len(path)
        g = slots[depth]
        if len(choices) == depth:
            if not budget.spend(group_cost[g]):
                return None, True
            slack = {
                item: ends[g]
                - max(depth, active.get(item, depth - distance) + distance)
                - (remaining - 1) * distance
                for item, remaining in pressures[g].items()
                if remaining
            }
            # An item cannot fit even in its earliest possible slots.
            options = []
            if all(room >= 0 for room in slack.values()):
                mandatory = {
                    item for item, room in slack.items() if room == 0 and item not in active
                }
                options = [
                    i
                    for i, used in enumerate(item_sets[g])
                    if left[g][i] and mandatory <= used and not any(item in active for item in used)
                ]
            rng = rngs[g]
            if len(options) > 1 and rng is not None:
                priorities = rng.exponential(size=len(options))
                ranked = []
                for candidate, draw in zip(options, priorities, strict=True):
                    used = item_sets[g][candidate]
                    if prioritize_counts:
                        counts = [pressures[g][item] for item in used]
                        rank = (
                            -max(counts, default=0),
                            -sum(counts),
                            float(draw) / left[g][candidate],
                        )
                    else:
                        room = min((slack[item] for item in used), default=ends[g] - depth)
                        weight = left[g][candidate] * (1 + distance / (room + 1))
                        rank = (0, 0, float(draw) / weight)
                    ranked.append((rank, candidate))
                options = [i for _, i in sorted(ranked)]
            choices.append(iter(options))
        i = next(choices[-1], None)
        if i is None:
            choices.pop()
            if not path or greedy:
                return None, False
            prev_g, prev_i = path.pop()
            left[prev_g][prev_i] += 1
            used = item_sets[prev_g][prev_i]
            for item in used:
                pressures[prev_g][item] += 1
            for item in used:
                del active[item]
            if len(path) >= distance - 1:
                expired_g, expired_i = path[1 - distance]
                for item in item_sets[expired_g][expired_i]:
                    active[item] = depth - distance
            continue
        path.append((g, i))
        left[g][i] -= 1
        used = item_sets[g][i]
        for item in used:
            pressures[g][item] -= 1
            active[item] = depth
        # Item sets in the last distance-1 slots are pairwise disjoint.
        if len(path) >= distance:
            expired_g, expired_i = path[-distance]
            for item in item_sets[expired_g][expired_i]:
                del active[item]
    return path, False


def retry_position(
    used: Items,
    previous: int,
    queued: Iterable[Items],
    future: Iterable[Items],
    normal: int,
    end: int,
    minimum: int,
) -> tuple[int, bool]:
    if not used:
        return normal, False
    # The index of the inserted retry would be position+1 relative to
    # the last served trial. Its insertion shifts later indices by one.
    hits = chain(
        (1 - previous,),
        (
            i
            for i, other in enumerate(chain(queued, islice(future, minimum - 1)), start=1)
            if used & other
        ),
        (end + minimum + 1,),
    )
    best_position, best_gap = normal, -1
    for before, after in pairwise(hits):
        low = max(normal, before)
        high = min(end, after - 1)
        if low > high:
            continue
        legal = max(low, before + minimum - 1)
        if legal <= high and after - legal >= minimum:
            return legal, False
        # Closest integer to the midpoint, choosing the earlier on a tie.
        best_here = max(low, min(high, (before + after - 1) // 2))
        gap = min(best_here + 1 - before, after - best_here)
        if gap > best_gap:
            best_position, best_gap = best_here, gap
        if high == end:
            break
    return best_position, True
