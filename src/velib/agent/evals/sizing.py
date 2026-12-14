"""Eval-side variants of code's sizing step: how many bikes, on other flows than Timestral's middle.

Code (`needs.bikes_needed`) plays the 3 steps on Timestral's 0.50 pick-ups and returns
and keeps the smallest number of bikes that turns away the fewest riders. Each variant
keeps code's direction and deadline, and plays code's own `needs._turned_away`, which
reads the 0.50 level; a variant only changes what that level holds:

- `mean_flows`: the equal-weight mean of the 21 levels, per target and step, then code's
  own `needs.bikes_needed`.
- `independent`: every pair of a pick-up level and a return level (441), the same pair
  held for the 3 steps, equal weight; the smallest number with the lowest average.
- `same_level`: the 21 pairs of a level with itself, the same way.
- `usual_floor` (a diagnostic): on the side that drives the move (pick-ups when adding,
  returns when removing), each step plays the larger of Timestral's 0.50 level and the
  usual value of that hour, then code's own `needs.bikes_needed`. With no usual value,
  code's own sizing.

Equal weights treat the 21 levels as equally likely, though the knots are 0.05 apart
except at the tails (0.01 and 0.99), so the tails weigh a little more than their share.
"""

import itertools
import math
import statistics
from collections.abc import Sequence
from typing import Final, Literal, get_args

from velib.agent import tables
from velib.agent.evals.replay import HourRiders
from velib.agent.job import needs

type Rule = Literal["code", "mean_flows", "independent", "same_level", "usual_floor"]
RULES: Final[tuple[Rule, ...]] = get_args(Rule.__value__)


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
        middle = lambda steps: [step[needs.MIDDLE] for step in steps]
        pickups, returns = middle(forecast.pickups), middle(forecast.returns)
        if direction == "add_bikes":
            pickups = [max(one, hour.pickups) for one, hour in zip(pickups, usual, strict=True)]
        else:
            returns = [max(one, hour.returns) for one, hour in zip(returns, usual, strict=True)]
        return needs.bikes_needed(
            bikes, docks, direction, at_step, _middle(forecast, pickups, returns)
        )
    if rule == "mean_flows":
        mean = _middle(
            forecast,
            [statistics.fmean(step.values()) for step in forecast.pickups],
            [statistics.fmean(step.values()) for step in forecast.returns],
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


def _middle(forecast: needs.Forecast, pickups: list[float], returns: list[float]) -> needs.Forecast:
    """`forecast` with these pick-ups and returns at the 0.50 level of each step, the level code plays.

    Built without validation: only the 0.50 level is read by `needs._turned_away`.
    """
    return needs.Forecast.model_construct(
        bikes=forecast.bikes,
        pickups=[{needs.MIDDLE: value} for value in pickups],
        returns=[{needs.MIDDLE: value} for value in returns],
    )
