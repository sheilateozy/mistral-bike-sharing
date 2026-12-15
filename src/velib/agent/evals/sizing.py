"""Eval-side variants of code's sizing step: how many bikes, on other flows than code's own.

Code (`needs.bikes_needed`) plays the 3 steps on each step's pick-ups and returns
averaged over Timestral's 21 levels with the job's weights (`needs.weighted_mean`), and
keeps the smallest number of bikes that turns away the fewest riders. Each variant keeps
code's direction and deadline and plays code's own `needs.bikes_needed` or
`needs._turned_away`; a variant only changes the flows played:

- `code`: the job's own sizing, unchanged.
- `earlier_middle`: the EARLIER design, kept only for comparison: Timestral's 0.50
  pick-ups and returns, as code sized before the weighted average replaced it.
- `mean_flows`: the equal-weight mean of the 21 levels.
- `independent`: every pair of a pick-up level and a return level (441), the same pair
  held for the 3 steps, equal weight; the smallest number with the lowest average.
- `same_level`: the 21 pairs of a level with itself, the same way.
- `usual_floor` (a diagnostic of the earlier design): on the side that drives the move
  (pick-ups when adding, returns when removing), each step plays the larger of
  Timestral's 0.50 level and the usual value of that hour. With no usual value, the
  earlier design's sizing.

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

type Rule = Literal[
    "code", "earlier_middle", "mean_flows", "independent", "same_level", "usual_floor"
]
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

    def sized(pickups: Sequence[float], returns: Sequence[float]) -> int:
        """Code's own sizing on these flows."""
        return needs.bikes_needed(
            bikes, docks, direction, at_step, pickups=pickups, returns=returns
        )

    pickups = [step[needs.MIDDLE] for step in forecast.pickups]
    returns = [step[needs.MIDDLE] for step in forecast.returns]
    if rule == "code":
        return sized(
            [needs.weighted_mean(step) for step in forecast.pickups],
            [needs.weighted_mean(step) for step in forecast.returns],
        )
    if rule == "earlier_middle" or (rule == "usual_floor" and usual is None):
        return sized(pickups, returns)
    if rule == "usual_floor" and usual is not None:
        if direction == "add_bikes":
            pickups = [max(one, hour.pickups) for one, hour in zip(pickups, usual, strict=True)]
        else:
            returns = [max(one, hour.returns) for one, hour in zip(returns, usual, strict=True)]
        return sized(pickups, returns)
    if rule == "mean_flows":
        return sized(
            [statistics.fmean(step.values()) for step in forecast.pickups],
            [statistics.fmean(step.values()) for step in forecast.returns],
        )
    if rule not in ("independent", "same_level"):
        raise ValueError(f"unknown sizing rule {rule}")
    pairs = (
        itertools.product(tables.KNOTS, repeat=2)
        if rule == "independent"
        else ((level, level) for level in tables.KNOTS)
    )
    played = [
        ([step[pickup] for step in forecast.pickups], [step[back] for step in forecast.returns])
        for pickup, back in pairs
    ]
    room = bikes if direction == "remove_bikes" else docks - bikes
    best_x, best = 0, math.inf
    for x in range(room + 1):
        lost = statistics.fmean(
            needs._turned_away(bikes, docks, direction, x, at_step, flows) for flows in played
        )
        if lost < best - needs.SAME_RIDERS:
            best_x, best = x, lost
    return best_x
