"""How sure a total over days is: a 95% range from resampling whole days.

Results on the same day share the same weather, events and riders, so they are not
independent: the day is the unit of uncertainty, and whole days are resampled.
"""

import random
from collections.abc import Callable, Sequence
from typing import Final

_SEED: Final = 20261214
_RESAMPLES: Final = 2_000


def resampled_range[T](
    days: Sequence[T],
    statistic: Callable[[Sequence[T]], float | None],
    *,
    min_days: int = 5,
) -> tuple[float, float] | None:
    """The 95% range of `statistic` over the days, from resampling whole days 2,000 times.

    Each resample draws as many days as there are, with replacement, from a fixed seed;
    the range is the 2.5th and 97.5th percentiles of the statistic. A resample where the
    statistic is None (nothing to divide by) is skipped. Below `min_days` days, None.
    """
    if len(days) < min_days:
        return None
    draw = random.Random(_SEED)  # noqa: S311 - a seeded resample of days for a range, not a secret
    found = sorted(
        value
        for value in (statistic(draw.choices(days, k=len(days))) for _ in range(_RESAMPLES))
        if value is not None
    )
    if not found:
        return None
    pick = lambda share: found[min(round(share * (len(found) - 1)), len(found) - 1)]
    return pick(0.025), pick(0.975)
