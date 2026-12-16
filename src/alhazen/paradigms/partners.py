"""Balanced directed partner assignments for fixed stimulus designs."""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Sequence

import numpy as np


def balanced_partners(
    items: Sequence[str],
    n_uses: int,
    rng: np.random.Generator,
    exclude: Callable[[str, str], bool] | None = None,
) -> dict[str, list[str]]:
    """Return an ordered list of `n_uses` partners for each item.

    Each item is a partner exactly `n_uses` times across the assignment.
    A pair is directed: `exclude(a, b)` may remove only one direction.
    No pair can have the same item on both ends. With no exclusions, pair
    counts differ by at most one. With exclusions, minimize the sum of
    squared allowed-pair counts subject to equal incoming counts; some
    allowed pairs may then be forced to have unequal counts or go unused.
    Shuffling and tie-breaking use only the injected generator.
    """
    if n_uses < 0:
        raise ValueError("n_uses must be 0 or more")
    n = len(items)
    if not n or len(set(items)) != n:
        raise ValueError("balanced_partners needs a non-empty list of distinct items")
    if not n_uses:
        return {item: [] for item in items}
    if n < 2:
        raise ValueError("balanced_partners needs at least two items to avoid self-pairs")
    ordered = [items[i] for i in rng.permutation(n)]
    if exclude is None:
        offsets = [int(i) + 1 for i in rng.permutation(n - 1)]
        offsets = (offsets * ((n_uses + n - 2) // (n - 1)))[:n_uses]
        return {
            item: [ordered[(i + offsets[j]) % n] for j in rng.permutation(n_uses)]
            for i, item in enumerate(ordered)
        }
    allowed = [
        [j for j, b in enumerate(ordered) if i != j and not exclude(a, b)]
        for i, a in enumerate(ordered)
    ]
    can_supply = [[i for i, row in enumerate(allowed) if j in row] for j in range(n)]
    for i, item in enumerate(ordered):
        if not allowed[i]:
            raise ValueError(f"balanced_partners: {item!r} has no eligible partner")
        if not can_supply[i]:
            raise ValueError(f"balanced_partners: {item!r} cannot be a partner for any item")
    pairs = _balanced_counts(allowed, can_supply, n_uses)
    assignments: dict[str, list[str]] = {}
    for i, item in enumerate(ordered):
        partners = [ordered[j] for j in allowed[i] for _ in range(pairs[i][j])]
        assignments[item] = [partners[j] for j in rng.permutation(n_uses)]
    return assignments


def _balanced_counts(
    allowed: list[list[int]], can_supply: list[list[int]], uses: int
) -> list[list[int]]:
    # Integral min-cost flow on a bipartite graph. The marginal cost of
    # adding the next count to a pair with k uses is (k+1)^2 - k^2. Reverse
    # edges let a shorter augmenting path reassign a previous pairing.
    n = len(allowed)
    pairs = [[0] * n for _ in range(n)]
    outgoing, incoming = [0] * n, [0] * n
    for _ in range(n * uses):
        pending = deque(i for i in range(n) if outgoing[i] < uses)
        in_queue = set(pending)
        distances = dict.fromkeys(pending, 0)
        predecessor: dict[int, int] = {}
        while pending:
            u = pending.popleft()
            in_queue.remove(u)
            if u < n:
                edges = ((n + j, 2 * pairs[u][j] + 1) for j in allowed[u])
            else:
                j = u - n
                edges = ((i, 1 - 2 * pairs[i][j]) for i in can_supply[j] if pairs[i][j])
            for v, cost in edges:
                candidate = distances[u] + cost
                if v in distances and distances[v] <= candidate:
                    continue
                distances[v] = candidate
                predecessor[v] = u
                if v not in in_queue:
                    pending.append(v)
                    in_queue.add(v)
        end = min(
            (j for j in range(n) if incoming[j] < uses and n + j in distances),
            key=lambda j: distances[n + j],
            default=None,
        )
        if end is None:
            raise ValueError(
                "balanced_partners: exclusions prevent equal partner counts "
                "(no perfect matching among the eligible pairs)"
            )
        incoming[end] += 1
        node = n + end
        while node in predecessor:
            parent = predecessor[node]
            if node >= n:
                pairs[parent][node - n] += 1
            else:
                pairs[node][parent - n] -= 1
            node = parent
        outgoing[node] += 1
    return pairs
