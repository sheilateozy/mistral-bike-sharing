"""Eval-side variants of code's sizing step: how many bikes, on other flows than Timestral's middle.

Code (`needs.bikes_needed`) plays the 3 steps on Timestral's 0.50 pick-ups and returns
and keeps the smallest number of bikes that turns away the fewest riders. Each variant
keeps code's direction and deadline, and plays code's own `needs._turned_away`, which
reads the 0.50 level; a variant only changes what that level holds:

- `mean_flows`: the equal-weight mean of the 21 levels, per target and step, then code's
  own `needs.bikes_needed`.
- `weighted_mean`: the same, but each level weighted by the share of outcomes it stands
  for (`LEVEL_WEIGHTS`, the spec's average of the levels).
- `independent`: every pair of a pick-up level and a return level (441), the same pair
  held for the 3 steps, equal weight; the smallest number with the lowest average.
- `same_level`: the 21 pairs of a level with itself, the same way.
- `usual_floor` (a diagnostic): on the side that drives the move (pick-ups when adding,
  returns when removing), each step plays the larger of Timestral's 0.50 level and the
  usual value of that hour, then code's own `needs.bikes_needed`. With no usual value,
  code's own sizing.

Equal weights (every variant but `weighted_mean`) treat the 21 levels as equally likely,
though the knots are 0.05 apart except at the tails (0.01 and 0.99), so the tails weigh a
little more than their share.
"""

import decimal
import itertools
import math
import statistics
from collections.abc import Mapping, Sequence
from typing import Final, Literal, get_args

from velib.agent import tables
from velib.agent.evals.replay import HourRiders
from velib.agent.job import needs

type Rule = Literal[
    "code", "mean_flows", "weighted_mean", "independent", "same_level", "usual_floor"
]
RULES: Final[tuple[Rule, ...]] = get_args(Rule.__value__)


def _weights(levels: Sequence[decimal.Decimal]) -> dict[decimal.Decimal, float]:
    """The share of outcomes each level stands for: from the midpoint with the level below
    to the midpoint with the level above (the trapezoid rule on the quantile function),
    with the tails below the first level and above the last given to the end levels."""
    ordered = sorted(levels)
    bounds = [decimal.Decimal(0)] + [(low + high) / 2 for low, high in itertools.pairwise(ordered)]
    bounds.append(decimal.Decimal(1))
    return {level: float(bounds[n + 1] - bounds[n]) for n, level in enumerate(ordered)}


# 0.03 for levels 0.01 and 0.99, 0.045 for 0.05 and 0.95, 0.05 for each of the 17 between.
LEVEL_WEIGHTS: Final = _weights(tables.KNOTS)


def bikes(
    rule: Rule,
    *,
    bikes: int,
    docks: int,
    direction: needs.Direction,
    at_step: int,
    forecast: needs.Forecast,
    usual: Sequence[HourRiders] | None = None,
) -> int:
    """The number of bikes `rule` moves for one need, with code's direction and deadline step.

    `usual` is the usual riders of the 3 hours, read only by `usual_floor`.
    """
    if rule == "code" or (rule == "usual_floor" and usual is None):
        return needs.bikes_needed(bikes, docks, direction, at_step, forecast)
    if rule == "usual_floor" and usual is not None:
        pickups = [step[needs.MIDDLE] for step in forecast.pickups]
        returns = [step[needs.MIDDLE] for step in forecast.returns]
        if direction == "add_bikes":
            pickups = [max(one, hour.pickups) for one, hour in zip(pickups, usual, strict=True)]
        else:
            returns = [max(one, hour.returns) for one, hour in zip(returns, usual, strict=True)]
        return needs.bikes_needed(
            bikes, docks, direction, at_step, _middle(forecast, pickups, returns)
        )
    if rule in ("mean_flows", "weighted_mean"):
        average = _plain if rule == "mean_flows" else _weighted
        mean = _middle(
            forecast,
            [average(step) for step in forecast.pickups],
            [average(step) for step in forecast.returns],
        )
        return needs.bikes_needed(bikes, docks, direction, at_step, mean)
    if rule not in ("independent", "same_level"):
        raise ValueError(f"unknown sizing rule {rule}")
    pairs = (
        itertools.product(tables.KNOTS, repeat=2)
        if rule == "independent"
        else ((level, level) for level in tables.KNOTS)
    )
    played = [
        _middle(
            forecast,
            [step[pickup] for step in forecast.pickups],
            [step[back] for step in forecast.returns],
        )
        for pickup, back in pairs
    ]
    room = bikes if direction == "remove_bikes" else docks - bikes
    best_x, best = 0, math.inf
    for x in range(room + 1):
        lost = statistics.fmean(
            needs._turned_away(bikes, docks, direction, x, at_step, one) for one in played
        )
        if lost < best - needs.SAME_RIDERS:
            best_x, best = x, lost
    return best_x


def _plain(levels: Mapping[decimal.Decimal, float]) -> float:
    """The equal-weight mean of one step's levels."""
    return statistics.fmean(levels.values())


def _weighted(levels: Mapping[decimal.Decimal, float]) -> float:
    """One step's levels averaged with each level's share of outcomes (`LEVEL_WEIGHTS`)."""
    return sum(LEVEL_WEIGHTS[level] * value for level, value in levels.items())


def _middle(forecast: needs.Forecast, pickups: list[float], returns: list[float]) -> needs.Forecast:
    """`forecast` with these pick-ups and returns at the 0.50 level of each step, the level code plays.

    Built without validation: only the 0.50 level is read by `needs._turned_away`.
    """
    return needs.Forecast.model_construct(
        bikes=forecast.bikes,
        pickups=[{needs.MIDDLE: value} for value in pickups],
        returns=[{needs.MIDDLE: value} for value in returns],
    )
