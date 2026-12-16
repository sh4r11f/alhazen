# Item spacing and balanced partners

Use item spacing when adjacent trials should not reuse a stimulus, including
when an item can appear in multiple roles. Name each relevant condition key:

```yaml
paradigm:
  kind: sequence
  item_keys: [item, partner]
  min_item_distance: 3
  n_per_condition: 2
  balance_over_time: true
  blocks:
    n_blocks: 2
```

Distance is the difference in **served-trial indices**: adjacent trials have
distance 1, so distance 3 requires two intervening trials. A key's value is a
stable item ID such as `image-a` (letters, digits, and `_.:/-`); the same ID
counts as the same item in any role. Use `item_keys: item` for just one key. In
Python, `SimpleSequence` and `ConstantStimuli` also accept
`item_keys=lambda condition: ...` returning the IDs used by that condition.
An item repeated within a trial counts once; a callable may return an empty
set for a condition that uses no items.

Item spacing defaults to off. It is available for sequence and constant
stimuli, not adaptive or adjustment schedules or immediate correction
trials. The planner keeps the ordinary shuffle if it already works.
Otherwise it tries randomized greedy orders with restarts, then backtracks
within the same work budget. It checks whether each item can still fit in
the current repeat or block. The random draw weights legal trials by their
remaining multiplicity and favors items with less slack to fit.
Near the count bound, some attempts put the most frequent remaining items
first and randomize ties by multiplicity.
This does not sample uniformly over complete orders, but it does not
impose rounds. For equal-count single-item plans close to the count bound
(within three trials of it), if search runs out of budget the planner can
fall back to randomized rounds containing each item once. When spacing is
on, `session.json` records `item_order_fallback`; a fallback also writes a
warning to the session log. Use that flag when interpreting lag or
predictability in the design. The same
seed and configuration give the same order. Each balanced repeat keeps its
own set of planned trials, and each block keeps its own plan. A block rest
does not reset spacing. With `shuffle: false`, the literal order must work.
A refusal reports item counts, a verified feasible distance, and a proven
upper bound. It reports the exact maximum only when those bounds meet.
A count bound or completed search can prove infeasibility. A
`search budget exhausted` error is not proof of infeasibility; a valid
order may exist. Search and small-plan diagnostics share a deterministic
work budget, with no retained table of past search states.

A non-completed attempt still goes back into its block's queue. The scheduler
checks both the previous and next overlapping trial (including in the next
block) and takes the first valid slot at or after its ordinary retry slot.
For `random_later` that slot is drawn with at least `retry_min_distance` other
queued trials before it, or all available trials if there are fewer. For
`end` there is only one slot to consider. When no allowed slot meets the item
minimum, the retry is still served in the slot maximizing its smaller gap to
an overlapping trial on either side (earliest on a tie). In particular, the
last trial can always retry even if no intervening trial is left.

With spacing on, `session.json` records the requested `min_item_distance`.
The trial table's `item_distance` is the gap to the closest previous served
trial sharing any item (blank if none), and `item_distance_shortfall` is true
when this gap is below the minimum. If an unavoidable retry is too close to
a **later** trial, that later trial's row shows the shortfall. The retry's
own row sets `item_retry_best_effort` if no legal slot was
available when it was re-queued. Paused attempts
and trials interrupted by a quit are recorded without scoring, so they too
are visible in the gap history and journal recovery. A mid-trial quit
stops the session with the condition still queued; its incomplete row
does not imply a normal `TRIAL_END` event. Duration estimation counts the completed
plan, not the unknown extra attempts. Simulation and test mode keep an
item-spaced plan's repetition counts: a smaller multiset may have no valid
order even when the full plan does.

## Assign partners before scheduling

```python
import numpy as np
from alhazen.paradigms import Condition, SimpleSequence, balanced_partners

items = ["item-a", "item-b", "item-c"]
rng = np.random.default_rng(2026)  # Use the injected scheduler RNG in a task.
partners = balanced_partners(items, n_uses=4, rng=rng)
conditions = [
    Condition({"item": item, "partner": partner})
    for item, assigned in partners.items()
    for partner in assigned
]
source = SimpleSequence(conditions, rng=rng, item_keys=("item", "partner"), min_item_distance=1)
```

The helper returns `n_uses` assignments per item; each item also serves as a
partner exactly `n_uses` times. Directed pair counts differ by at most one
without exclusions. An optional `exclude(a, b)` forbids additional ordered
pairs, on top of self-pairs. When exclusions make floor/ceiling balance
impossible, the helper minimizes the sum of squared pair counts while
preserving equal partner totals. If even equal totals cannot be achieved, it
refuses the request with the reason. Partner balance does not imply a
feasible spaced order: in the three-item example, every pair shares at
least one item with every other pair, so the largest distance is 1.

## Remaining rig checks

Tested headlessly with the simulated display and fakes; not run on a
physical rig, display, tracker, or NI-DAQ. On the rig, verify a normal run and
a between-block rest preserve the intended item order over actual
presentations; induce a fixation failure and a pause and check the observed
retry gaps against the trial rows. If the experiment sends sync pulses,
verify on the acquisition system that retries and block rests leave the
task's usual event timing and alignment intact.
