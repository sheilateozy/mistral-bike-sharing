"""Which stations get a run this hour, by code, and in what order.

No LLM and no database here: the job reads the inputs and saves the results. The agent
chooses the move; code only picks the stations. It plays Timestral's average pick-ups and
returns over the next 3 hours against the bikes there now, with no bikes moved, and counts
the riders who would find no bike or no free dock. A station gets a run when that count
reaches `min_turned_away`, and the station with the most comes first.

A step is one of the next three hours: step 1 ends at t+1, step 3 at t+3. A forecast
count is rounded half up (`floor(x + 0.5)`), not to even. "Full" is a rounded count at or
above the docks, "empty" one at or below 0: the forecast can go past either end.
"""

import decimal
import math
from collections.abc import Mapping, Sequence
from typing import Final, Literal

import pydantic

from velib.agent import tables

type Levels = Mapping[decimal.Decimal, float]
type Skipped = Literal["no_reading", "no_forecast"]

STEPS: Final = 3
MIDDLE: Final = decimal.Decimal("0.50")
# The share of outcomes each of Timestral's 21 levels stands for, from the spec: 0.03 for
# levels 0.01 and 0.99, 0.045 for 0.05 and 0.95, 0.05 for each of the 17 between. They add
# up to 1. Each step's pick-ups and returns are averaged with these weights, to see who
# would be turned away; the agent is shown the same averages.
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
    station id is then empty. `steps` holds each step's chances of full and of empty.
    `turned_away` is the riders turned away over the 3 hours if no bikes move, played on
    the averages. `pickups_average` and `returns_average` are each step's weighted average
    of the 21 levels.
    """

    model_config = pydantic.ConfigDict(frozen=True)

    station_id: int
    skipped: Skipped | None = None
    bikes_now: int | None = None
    docks: int | None = None
    steps: list[StepChance] = pydantic.Field(default_factory=list)
    turned_away: float = 0.0
    pickups_average: list[float] = pydantic.Field(default_factory=list)
    returns_average: list[float] = pydantic.Field(default_factory=list)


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


def turned_away(
    bikes: int, docks: int, *, pickups: Sequence[float], returns: Sequence[float]
) -> float:
    """Riders turned away over the steps when no bikes move.

    Each step adds the returns and takes away the pick-ups. What goes above the docks is
    riders with no dock, below 0 riders with no bike, and the count is then brought back
    inside 0 to docks.
    """
    count, lost = float(bikes), 0.0
    for taken, brought in zip(pickups, returns, strict=True):
        count += brought - taken
        lost += max(0.0, count - docks) + max(0.0, -count)
        count = min(max(count, 0.0), float(docks))
    return lost


def work_out(station: StationNow) -> Need:
    """Everything code works out for one station at the clock."""
    if station.bikes is None or station.free_docks is None:
        return Need(station_id=station.station_id, skipped="no_reading")
    if station.forecast is None:
        return Need(station_id=station.station_id, skipped="no_forecast")
    bikes, forecast = station.bikes, station.forecast
    docks = bikes + station.free_docks
    pickups = [weighted_mean(levels) for levels in forecast.pickups]
    returns = [weighted_mean(levels) for levels in forecast.returns]
    return Need(
        station_id=station.station_id,
        bikes_now=bikes,
        docks=docks,
        steps=[step_chance(levels, docks) for levels in forecast.bikes],
        turned_away=turned_away(bikes, docks, pickups=pickups, returns=returns),
        pickups_average=pickups,
        returns_average=returns,
    )


def need_list(worked_out: Sequence[Need], *, min_turned_away: float) -> list[Need]:
    """The stations that get a run: the most riders turned away first, then the lower id."""
    return sorted(
        (need for need in worked_out if need.turned_away >= min_turned_away),
        key=lambda need: (-need.turned_away, need.station_id),
    )
