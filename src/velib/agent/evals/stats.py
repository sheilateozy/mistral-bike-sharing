"""How sure a paired difference is: agent minus code, decision by decision, on the same station-hours.

Decisions on the same day share the same weather, events and riders, so they are
not independent: the day is the unit of uncertainty. Two guides shaped this. Miller,
"Adding Error Bars to Evals" (arXiv 2411.00640, 2024): report the paired mean
difference with a clustered standard error. Cameron and Miller, "A Practitioner's
Guide to Cluster-Robust Inference" (J. Human Resources 50(2), 2015): with few
clusters, use the small-sample correction G/(G-1) and t with G-1 degrees of freedom,
and expect even that to be too sure below a few dozen clusters. So beside the range
an exact test is given that needs no large sample: flip the sign of each day's total
difference in every possible way, and see how often the total is as far from 0 as
the real one (a sign-flip permutation test, valid if the difference is symmetric
around 0 when there is no real difference).
"""

import dataclasses
import datetime
import itertools
import math
import random
from collections.abc import Callable, Mapping, Sequence
from typing import Final

# t at 97.5% for 1 to 30 degrees of freedom; past 30, the normal 1.96 is close enough.
_T_975: Final = (
    12.706, 4.303, 3.182, 2.776, 2.571, 2.447, 2.365, 2.306, 2.262, 2.228,
    2.201, 2.179, 2.160, 2.145, 2.131, 2.120, 2.110, 2.101, 2.093, 2.086,
    2.080, 2.074, 2.069, 2.064, 2.060, 2.056, 2.052, 2.048, 2.045, 2.042,
)  # fmt: skip
_Z_975: Final = 1.959964
_Z_80: Final = 0.841621
# Up to this many days every sign pattern is tried; past it, a fixed random sample of them.
_EXACT_DAYS: Final = 16
_SAMPLED_PATTERNS: Final = 20_000
_SEED: Final = 20261214


@dataclasses.dataclass(frozen=True)
class Paired:
    """Paired differences (agent minus code; below 0 means the agent turned away fewer riders).

    `better`, `worse` and `same` count decisions. `low` and `high` are the 95% range
    of the mean, and `p_value` the two-sided sign-flip test over days; all three are
    None with fewer than the minimum number of days.
    """

    decisions: int
    days: int
    mean: float
    better: int
    worse: int
    same: int
    low: float | None
    high: float | None
    p_value: float | None


def paired(by_day: Mapping[datetime.date, Sequence[float]], *, min_days: int = 5) -> Paired:
    """Count, average and put a day-clustered range on paired differences grouped by day.

    The range is the mean plus or minus t(G-1) times the clustered standard error,
    with G days and the G/(G-1) correction. Below `min_days` days no range and no
    test are given, because a handful of days can't say how much days differ.
    """
    days = {day: list(values) for day, values in by_day.items() if values}
    every = [value for values in days.values() for value in values]
    count, groups = len(every), len(days)
    mean = sum(every) / count if count else 0.0
    low = high = p_value = None
    if groups >= max(min_days, 2):
        squares = sum(sum(value - mean for value in values) ** 2 for values in days.values())
        error = math.sqrt(groups / (groups - 1) * squares) / count
        t = _T_975[groups - 2] if groups - 1 <= len(_T_975) else _Z_975
        low, high = mean - t * error, mean + t * error
        p_value = _sign_flip([sum(values) for values in days.values()])
    return Paired(
        decisions=count,
        days=groups,
        mean=mean,
        better=sum(value < 0 for value in every),
        worse=sum(value > 0 for value in every),
        same=sum(value == 0 for value in every),
        low=low,
        high=high,
        p_value=p_value,
    )


def _sign_flip(day_totals: Sequence[float]) -> float:
    """The share of sign patterns whose total is at least as far from 0 as the real total."""
    observed = abs(sum(day_totals)) - 1e-9
    if len(day_totals) <= _EXACT_DAYS:
        patterns = list(itertools.product((1, -1), repeat=len(day_totals)))
    else:
        draw = random.Random(_SEED)  # noqa: S311 - a seeded draw of sign patterns for a statistical test, not a secret
        patterns = [
            tuple(draw.choice((1, -1)) for _ in day_totals) for _ in range(_SAMPLED_PATTERNS)
        ]
    extreme = sum(
        abs(sum(sign * total for sign, total in zip(pattern, day_totals, strict=True))) >= observed
        for pattern in patterns
    )
    return extreme / len(patterns)


def decisions_needed(*, sd: float, effect: float) -> int:
    """Paired decisions needed to see a mean difference of `effect` riders, if it is real.

    The usual formula for a paired mean, (z at 97.5% + z at 80%)^2 x sd^2 / effect^2:
    a two-sided test at 5% that finds a real `effect` 8 times in 10. `sd` is the
    spread of single differences. It assumes independent decisions: decisions on the
    same day are not, so the real need is larger by the design effect, 1 + (m - 1) x rho,
    for m decisions a day whose differences correlate by rho.
    """
    return math.ceil((_Z_975 + _Z_80) ** 2 * sd**2 / effect**2)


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
