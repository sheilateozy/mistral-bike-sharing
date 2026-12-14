"""The anomaly trigger, by code: did a station's trips over the last three hours leave Timestral's range?

The spec's "The anomaly trigger" (agent-plan-v2). The forecast used is the one
made at t minus 3 hours: its steps 1 to 3 are the three hours that just ended. A
newer one is not used, because it has already read the odd hours as history.
A trip is one pick-up or one return; truck moves are already kept out of both.

- Gone quiet: real trips at or below the bottom (the 3-step sums of the low
  level of pick-ups plus the low level of returns), and a middle of 3 trips or more.
- Surge: real pick-ups alone above the top of the pick-ups range (the 3-step
  sum of the high level), and a middle of 3 pick-ups or more. Returns are left
  out, because a full station caps them.

One reading the spec leaves open: if both would fire, it is a surge.
No database here: the job reads the rows and saves the readings.
"""

import decimal
from typing import Final, Literal

import pydantic

type Kind = Literal["quiet", "surge"]
type Outcome = Literal["sent", "held_back"]

STEPS: Final = 3
LOW: Final = decimal.Decimal("0.05")
MIDDLE: Final = decimal.Decimal("0.50")
HIGH: Final = decimal.Decimal("0.95")
# Neither side fires on a middle below this many trips (quiet) or pick-ups (surge).
MIN_MIDDLE: Final = 3.0


class HourTrips(pydantic.BaseModel):
    """One hour's real riders; a count is None when the hour has no flow data."""

    model_config = pydantic.ConfigDict(frozen=True)

    pickups: int | None
    returns: int | None


class TripsForecast(pydantic.BaseModel):
    """The forecast made at t-3h for pick-ups and returns: three steps, levels to values."""

    model_config = pydantic.ConfigDict(frozen=True)

    pickups: list[dict[decimal.Decimal, float]]
    returns: list[dict[decimal.Decimal, float]]


class Window(pydantic.BaseModel):
    """One station's last three hours, oldest first (None for a missing row), and their forecast."""

    model_config = pydantic.ConfigDict(frozen=True)

    hours: list[HourTrips | None]
    forecast: TripsForecast | None


class Reading(pydantic.BaseModel):
    """What the trigger saw at one station. `skipped` when a row, a count or the forecast is missing."""

    model_config = pydantic.ConfigDict(frozen=True)

    skipped: bool = False
    kind: Kind | None = None
    trips_real: int = 0
    trips_bottom: float = 0.0
    trips_middle: float = 0.0
    trips_top: float = 0.0
    pickups_real: int = 0
    pickups_bottom: float = 0.0
    pickups_middle: float = 0.0
    pickups_top: float = 0.0


def _sum(steps: list[dict[decimal.Decimal, float]], level: decimal.Decimal) -> float:
    return sum(step[level] for step in steps)


def read(window: Window) -> Reading:
    """The trigger's reading of one station's window."""
    hours = window.hours
    forecast = window.forecast
    if (
        forecast is None
        or len(hours) != STEPS
        or any(hour is None or hour.pickups is None or hour.returns is None for hour in hours)
    ):
        return Reading(skipped=True)
    pickups = sum(hour.pickups or 0 for hour in hours if hour is not None)
    returns = sum(hour.returns or 0 for hour in hours if hour is not None)
    reading = Reading(
        trips_real=pickups + returns,
        trips_bottom=_sum(forecast.pickups, LOW) + _sum(forecast.returns, LOW),
        trips_middle=_sum(forecast.pickups, MIDDLE) + _sum(forecast.returns, MIDDLE),
        trips_top=_sum(forecast.pickups, HIGH) + _sum(forecast.returns, HIGH),
        pickups_real=pickups,
        pickups_bottom=_sum(forecast.pickups, LOW),
        pickups_middle=_sum(forecast.pickups, MIDDLE),
        pickups_top=_sum(forecast.pickups, HIGH),
    )
    surge = reading.pickups_real > reading.pickups_top and reading.pickups_middle >= MIN_MIDDLE
    quiet = reading.trips_real <= reading.trips_bottom and reading.trips_middle >= MIN_MIDDLE
    kind: Kind | None = "surge" if surge else "quiet" if quiet else None
    return reading.model_copy(update={"kind": kind})


def outcome(now: Reading, *, before: Reading) -> Outcome | None:
    """Sent in the first hour a station fires; held back if it also fired the hour before.

    None when it didn't fire now. `before` is the same trigger worked out at t-1h.
    """
    if now.kind is None:
        return None
    return "held_back" if before.kind is not None else "sent"
