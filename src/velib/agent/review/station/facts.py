"""What the job hands one station's run: every fact the context holds, already worked out by code.

The hourly job fills a `StationFacts` from the database; the station task turns
it into the "Context" text, the per-run `submit_decision` schema and the checks.
Nothing here reads the database.

Times: `clock` is the job's clock t, the end of the last whole hour, in UTC. A
step is one of the next three hours: step 1 ends at t+1, step 3 at t+3. Paris
clock times are written as "14:00" and always name the START of an hour.
"""

import datetime
from typing import Literal

import pydantic

type Direction = Literal["add_bikes", "remove_bikes"]
type AnomalyKind = Literal["quiet", "surge"]
type DayKind = Literal["working day", "weekend or holiday"]


class _Fact(pydantic.BaseModel):
    """A fact the job worked out: frozen, and no field may be left out by mistake."""

    model_config = pydantic.ConfigDict(frozen=True, extra="forbid")


class ThreeLevels(_Fact):
    """One forecast at three levels: low, middle and high.

    For the need-list facts these are levels 0.10, 0.50 and 0.90. For the anomaly
    facts they are 0.05, 0.50 and 0.95. Never rounded.
    """

    low: float
    middle: float
    high: float


class StepFacts(_Fact):
    """Timestral's view of one of the next three hours, and the usual riders in it."""

    step: int  # 1, 2 or 3
    paris_start: str  # the Paris time the hour starts, such as "14:00"
    chance_full: float  # 0 to 0.99, as the spec's "Chance" defines it, for this step alone
    chance_empty: float
    bikes: ThreeLevels  # the bike count at the end of the hour, levels 0.10/0.50/0.90
    pickups: ThreeLevels
    returns: ThreeLevels
    pickups_average: float  # the weighted average of the 21 levels, which the sizing plays
    returns_average: float
    usual_pickups: float | None  # the averages approach; None when history has no such hour
    usual_returns: float | None


class StationState(_Fact):
    """The station's own flags in the row ending at t; None when not known."""

    renting: bool | None
    returning: bool | None
    installed: bool | None
    dead: bool | None
    hours_since_last_trip: int | None  # whole hours since the last hour with a pick-up or return


class WeatherHour(_Fact):
    """The weather forecast for one of the next three hours, as fetched at or before t."""

    paris_start: str
    words: str  # the weather code in words, such as "slight rain"
    rain_mm: float | None
    temperature_c: float | None
    wind_kmh: float | None


class Proposal(_Fact):
    """Code's proposal. "No move" is `bikes_needed` 0 with `direction` and `by_when` None.

    `by_when` is "now" or one of `StationFacts.by_when_choices`, and None when no
    bikes are needed.
    """

    direction: Direction | None
    bikes_needed: int
    by_when: str | None


class AnomalyHour(_Fact):
    """One of the three hours that just ended, at a station where an anomaly fired."""

    paris_start: str
    pickups: int
    returns: int
    forecast_pickups: ThreeLevels  # levels 0.05/0.50/0.95, from the forecast made at t-3h
    forecast_returns: ThreeLevels
    usual_pickups: float | None
    usual_returns: float | None
    bikes: int | None  # at the end of the hour
    free_docks: int | None
    minutes_full: int
    minutes_empty: int


class AnomalyFacts(_Fact):
    """Only when an anomaly fired at the station this hour, and it was sent (not a repeat)."""

    kind: AnomalyKind
    hours: list[AnomalyHour]  # the three hours that just ended, oldest first


class EarlierReport(_Fact):
    """One report of an earlier answer, with its citation brackets already stripped."""

    kind: str
    reason: str


class EarlierAnswer(_Fact):
    """One answer the agent gave for this station in the last 6 hours, brackets stripped.

    The move is the one that was saved: with "keep", the proposed move then.
    """

    paris_time: str  # such as "Mon 1 Dec 14:00", the Paris time of that answer's clock
    decision: Literal["keep", "change"]
    direction: Direction | None
    bikes_needed: int
    by_when: str | None
    reason: str
    reports: list[EarlierReport]
    note_for_next_run: str | None  # the note that answer left for this run


class StationFacts(_Fact):
    """Everything one station's run is told at the start, under the "Context" heading."""

    clock: datetime.datetime  # t, in UTC; never shown as UTC to the agent
    paris_time: str  # the time now in Paris, such as "14:00"
    paris_date: str  # such as "Monday 1 December 2026"
    weekday: str  # such as "Monday"
    day_kind: DayKind
    on_need_list: bool
    anomaly_fired: bool  # an anomaly fired AND was sent to the agent; then `anomaly` is set
    station_id: int
    name: str
    # Where the station is: from `public.stations`, and the arrondissement from the
    # start of its station code. None when not known, or for a station outside Paris.
    latitude: float | None
    longitude: float | None
    arrondissement: int | None
    bikes_now: int
    docks: int  # bikes plus free docks in the row ending at t
    proposal: Proposal
    steps: list[StepFacts]  # three, step 1 first
    state: StationState
    weather: list[WeatherHour]  # up to three; empty when no forecast was fetched
    earlier: list[EarlierAnswer]  # oldest first; empty when none
    anomaly: AnomalyFacts | None
    # The Paris start times of the hours ending t+1, t+2, t+3: the clock hours t to t+2
    # that `by_when` may name besides "now". Three, in order.
    by_when_choices: list[str]

    @pydantic.model_validator(mode="after")
    def _anomaly_matches(self) -> StationFacts:
        """`anomaly` is set exactly when an anomaly fired, and a run has a reason to exist."""
        if self.anomaly_fired != (self.anomaly is not None):
            raise ValueError("anomaly is set exactly when anomaly_fired is true")
        if not (self.on_need_list or self.anomaly_fired):
            raise ValueError("a station gets a run only from the need list or an anomaly")
        return self
