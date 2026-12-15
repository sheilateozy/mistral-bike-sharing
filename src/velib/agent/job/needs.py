"""What each station needs, by code: will it fill or empty, which way, by when, and how many bikes.

No LLM and no database here: the job reads the inputs and saves the results.
The rules are the spec's "What each station needs" (agent-plan-v2), with three
readings of it written down where the spec is silent:

- A forecast count is rounded half up (`floor(x + 0.5)`), not to even. "Full" is
  a rounded count at or above the docks, "empty" one at or below 0: the forecast
  can go past either end, and past the end is still full or empty. The same
  reading was used when the threshold was measured on the development days.
- If a station could both fill and empty with equal chances, the side whose
  test passes at the earlier step wins, then "add bikes".
- A station whose forecast rows are missing is skipped as "no forecast", like a
  station with no reading.

A step is one of the next three hours: step 1 ends at t+1, step 3 at t+3. The
deadline is the start of an hour: step 1's start is t itself.
"""

import decimal
import math
from collections.abc import Callable, Mapping, Sequence
from typing import Final, Literal

import pydantic

from velib.agent import tables

type Levels = Mapping[decimal.Decimal, float]
type Direction = Literal["add_bikes", "remove_bikes"]
type Skipped = Literal["no_reading", "no_forecast"]
# How candidates are sorted into the need list (see `need_list`).
type Order = Literal["chance_times_riders", "chance"]
# Decimal places kept of chance x riders expected when sorting.
PRODUCT_DIGITS: Final = 6

STEPS: Final = 3
MIDDLE: Final = decimal.Decimal("0.50")
# The share of outcomes each of Timestral's 21 levels stands for, from the spec: 0.03 for
# levels 0.01 and 0.99, 0.045 for 0.05 and 0.95, 0.05 for each of the 17 between. They add
# up to 1; sizing plays each step's pick-ups and returns averaged with these weights.
LEVEL_WEIGHTS: Final = {
    level: decimal.Decimal(
        "0.03"
        if level in (decimal.Decimal("0.01"), decimal.Decimal("0.99"))
        else "0.045"
        if level in (decimal.Decimal("0.05"), decimal.Decimal("0.95"))
        else "0.05"
    )
    for level in tables.KNOTS
}
# The thresholds the spec allows: each is a pair of Timestral's levels (p and 1 - p).
ALLOWED_THRESHOLDS: Final = tuple(
    decimal.Decimal(value)
    for value in ("0.01", "0.05", "0.10", "0.15", "0.20", "0.25", "0.30", "0.40", "0.50")
)
# Two sums of riders this close are the same number, so the smaller x wins.
SAME_RIDERS: Final = 1e-9
SIZING_RULE: Final = "weighted_mean_flows"


def weighted_mean(levels: Levels) -> float:
    """One step's 21 levels averaged with each level's share of outcomes (`LEVEL_WEIGHTS`)."""
    return sum(float(LEVEL_WEIGHTS[level]) * value for level, value in levels.items())


def whole(value: float) -> int:
    """`value` rounded to the nearest whole bike, a half going up."""
    return math.floor(value + 0.5)


class Forecast(pydantic.BaseModel):
    """One station's forecast made at the clock: per target, three steps of 21 levels each."""

    model_config = pydantic.ConfigDict(frozen=True)

    bikes: list[dict[decimal.Decimal, float]]
    pickups: list[dict[decimal.Decimal, float]]
    returns: list[dict[decimal.Decimal, float]]

    @pydantic.model_validator(mode="after")
    def _three_whole_steps(self) -> Forecast:
        """Every target has its three steps, each with every level."""
        for steps in (self.bikes, self.pickups, self.returns):
            if len(steps) != STEPS or any(set(step) != set(tables.KNOTS) for step in steps):
                raise ValueError("a forecast needs three steps of all 21 levels per target")
        return self


class StationNow(pydantic.BaseModel):
    """One station at the clock: the row ending at t, and the forecast made at t.

    `bikes` and `free_docks` are None when the station sent no fresh reading at
    the end of the hour. `forecast` is None when the forecast run has no rows for it.
    """

    model_config = pydantic.ConfigDict(frozen=True)

    station_id: int
    bikes: int | None
    free_docks: int | None
    forecast: Forecast | None


class StepChance(pydantic.BaseModel):
    """The chance of full and of empty at one step alone."""

    model_config = pydantic.ConfigDict(frozen=True)

    chance_full: float
    chance_empty: float


class Need(pydantic.BaseModel):
    """What code worked out for one station.

    `skipped` is set when nothing could be worked out; every other field but the
    station id is then empty. For a station that isn't a candidate, the chances
    are set and the move fields are None. `by_when_step` is 0 for "now", else
    the step whose hour starts at the deadline (1 for t, 2 for t+1, 3 for t+2).
    `chance` is the chosen direction's chance; with `riders_expected` it sets the order.
    `pickups_average` and `returns_average` are each step's weighted average of the 21
    levels, which the sizing plays; set for every station with a forecast.
    """

    model_config = pydantic.ConfigDict(frozen=True)

    station_id: int
    skipped: Skipped | None = None
    bikes_now: int | None = None
    docks: int | None = None
    steps: list[StepChance] = pydantic.Field(default_factory=list)
    chance_full: float = 0.0
    chance_empty: float = 0.0
    could_fill: bool = False
    could_empty: bool = False
    direction: Direction | None = None
    first_step: int | None = None
    by_when_step: int | None = None
    bikes_needed: int | None = None
    chance: float = 0.0
    riders_expected: float = 0.0
    pickups_average: list[float] = pydantic.Field(default_factory=list)
    returns_average: list[float] = pydantic.Field(default_factory=list)

    @property
    def candidate(self) -> bool:
        """Whether the station could fill or could empty."""
        return self.could_fill or self.could_empty


def _is_full(value: float, docks: int) -> bool:
    return whole(value) >= docks


def _is_empty(value: float) -> bool:
    return whole(value) <= 0


def step_chance(levels: Levels, docks: int) -> StepChance:
    """The chances at one step: 1 minus the lowest full level, and the highest empty level."""
    full = [level for level, value in levels.items() if _is_full(value, docks)]
    empty = [level for level, value in levels.items() if _is_empty(value)]
    return StepChance(
        chance_full=float(1 - min(full)) if full else 0.0,
        chance_empty=float(max(empty)) if empty else 0.0,
    )


def _first_passing(
    steps: Sequence[Levels], level: decimal.Decimal, passes: Callable[[float], bool]
) -> int | None:
    """The first step (1 to 3) whose value at `level` passes, or None."""
    for number, levels in enumerate(steps, start=1):
        if passes(levels[level]):
            return number
    return None


def _turned_away(
    bikes: int,
    docks: int,
    direction: Direction,
    x: int,
    at_step: int,
    flows: tuple[Sequence[float], Sequence[float]],
) -> float:
    """Riders turned away over the three steps if `x` bikes move at the start of `at_step`.

    `flows` is each step's pick-ups and each step's returns. `at_step` 0 ("now") and 1
    both change the count before step 1. Each step adds the returns and takes away the
    pick-ups; what goes above the docks is riders with no dock, below 0 riders with no
    bike, and the count is then brought back inside 0 to docks.
    """
    pickups, returns = flows
    count = float(bikes)
    lost = 0.0
    change = x if direction == "add_bikes" else -x
    for step in range(1, STEPS + 1):
        if step == max(at_step, 1):
            count += change
        count += returns[step - 1] - pickups[step - 1]
        lost += max(0.0, count - docks) + max(0.0, -count)
        count = min(max(count, 0.0), float(docks))
    return lost


def bikes_needed(
    bikes: int,
    docks: int,
    direction: Direction,
    at_step: int,
    *,
    pickups: Sequence[float],
    returns: Sequence[float],
) -> int:
    """The smallest whole number of bikes that turns away the fewest riders; can be 0.

    `pickups` and `returns` are the flows played in each of the three steps: the job
    passes the weighted averages (`weighted_mean`).
    """
    room = bikes if direction == "remove_bikes" else docks - bikes
    best_x, best = 0, math.inf
    for x in range(room + 1):
        lost = _turned_away(bikes, docks, direction, x, at_step, (pickups, returns))
        if lost < best - SAME_RIDERS:
            best_x, best = x, lost
    return best_x


def work_out(station: StationNow, *, threshold: decimal.Decimal) -> Need:
    """Everything code works out for one station at the clock, with fill-or-empty `threshold`."""
    if threshold not in ALLOWED_THRESHOLDS:
        raise ValueError(f"threshold {threshold} is not one the spec allows")
    if station.bikes is None or station.free_docks is None:
        return Need(station_id=station.station_id, skipped="no_reading")
    if station.forecast is None:
        return Need(station_id=station.station_id, skipped="no_forecast")
    bikes, forecast = station.bikes, station.forecast
    docks = bikes + station.free_docks
    steps = [step_chance(levels, docks) for levels in forecast.bikes]
    pickups_average = [weighted_mean(levels) for levels in forecast.pickups]
    returns_average = [weighted_mean(levels) for levels in forecast.returns]
    chance_full = max(step.chance_full for step in steps)
    chance_empty = max(step.chance_empty for step in steps)
    fill_step = _first_passing(forecast.bikes, 1 - threshold, lambda v: _is_full(v, docks))
    empty_step = _first_passing(forecast.bikes, threshold, _is_empty)
    base = Need(
        station_id=station.station_id,
        bikes_now=bikes,
        docks=docks,
        steps=steps,
        chance_full=chance_full,
        chance_empty=chance_empty,
        could_fill=fill_step is not None,
        could_empty=empty_step is not None,
        pickups_average=pickups_average,
        returns_average=returns_average,
    )
    if fill_step is None and empty_step is None:
        return base
    direction: Direction
    if empty_step is None:
        direction = "remove_bikes"
    elif fill_step is None:
        direction = "add_bikes"
    elif chance_full != chance_empty:
        direction = "remove_bikes" if chance_full > chance_empty else "add_bikes"
    else:
        direction = "remove_bikes" if fill_step < empty_step else "add_bikes"
    # The chosen side's test passed, so its step is set.
    first_step = (fill_step if direction == "remove_bikes" else empty_step) or 0
    by_when_step = 0 if bikes >= docks or bikes <= 0 else first_step
    middle = forecast.returns if direction == "remove_bikes" else forecast.pickups
    return base.model_copy(
        update={
            "direction": direction,
            "first_step": first_step,
            "by_when_step": by_when_step,
            "bikes_needed": bikes_needed(
                bikes,
                docks,
                direction,
                by_when_step,
                pickups=pickups_average,
                returns=returns_average,
            ),
            "chance": chance_full if direction == "remove_bikes" else chance_empty,
            "riders_expected": sum(step[MIDDLE] for step in middle),
        }
    )


def need_list(worked_out: Sequence[Need], *, order: Order) -> list[Need]:
    """Every candidate whose bikes needed is above 0, in `order`, with no limit on length.

    The order only sets each listed station's rank. chance_times_riders: chance
    times riders expected, highest first; ties go to the higher chance, then the
    lower id. chance: chance, then riders expected, then the
    lower id. The first is the spec's; the second is kept so the old order can be run.
    """
    candidates = [need for need in worked_out if need.candidate and (need.bikes_needed or 0) > 0]
    if order == "chance_times_riders":
        # Rounded so that equal products tie despite float error (0.15 x 12 vs 0.10 x 18).
        candidates.sort(
            key=lambda need: (
                -round(need.chance * need.riders_expected, PRODUCT_DIGITS),
                -need.chance,
                need.station_id,
            )
        )
    else:
        candidates.sort(key=lambda need: (-need.chance, -need.riders_expected, need.station_id))
    return candidates
