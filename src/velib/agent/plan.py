"""From a forecast to a stocking plan: pure arithmetic, no database and no clock.

The question, per station: how many bikes should it hold at 06:00? A station
fails a rider in two ways. With too few bikes a rider finds none to take; with
too many a rider finds no free dock to return to. So the day's riders are
played through the station from every possible starting count, and the count
that turns away the fewest riders is the target.

This is the "user dissatisfaction function" of Raviv and Kolka (2013), "Optimal
inventory management of a bike-sharing station", played here on one day's
riders hour by hour, with the good range of Schuijbroek and others (2017).
"""

import dataclasses
import datetime
import zoneinfo
from collections.abc import Sequence

from velib.agent.tables import DraftRule, StationState

PARIS = zoneinfo.ZoneInfo("Europe/Paris")
# The planned day: the hours that start at 06:00, 07:00, ... 19:00 in Paris.
FIRST_PLAN_HOUR = 6
PLAN_HOURS = 14
# A count this close to the lowest point of the curve is good enough: no truck is sent.
GOOD_RANGE_RIDERS = 1.0
# Two points of a curve this close are a tie. The curve is sums of floats, so equal
# points can differ in their last bits.
_TIE = 1e-9


@dataclasses.dataclass(frozen=True)
class Riders:
    """One day's riders at one station: how many want a bike and a dock in each hour.

    Both run over the same hours, oldest first. They are forecasts or estimates,
    so they need not be whole numbers. Raises ValueError if the two differ in length.
    """

    pickups: tuple[float, ...]
    returns: tuple[float, ...]

    def __post_init__(self) -> None:
        if len(self.pickups) != len(self.returns):
            raise ValueError(
                f"{len(self.pickups)} hours of pickups and {len(self.returns)} of returns"
            )


@dataclasses.dataclass(frozen=True)
class TurnedAway:
    """The riders one play of a day turned away: those who found no bike, and no free dock."""

    no_bike: float
    no_dock: float

    @property
    def total(self) -> float:
        """Both kinds together: the one number every plan is scored in."""
        return self.no_bike + self.no_dock


@dataclasses.dataclass(frozen=True)
class StationFacts:
    """What a station reported at the plan's clock: one `station_status_15min` row.

    `bikes` and `free_docks` are None when the station's newest reading was too
    old to count. `is_dead` means it has not reported for over 24 hours.
    """

    bikes: int | None
    free_docks: int | None
    is_installed: bool
    is_renting: bool
    is_returning: bool
    is_dead: bool


@dataclasses.dataclass(frozen=True)
class Draft:
    """One station's draft plan, as the columns of `agent.plans` hold it.

    `curve[n]` is the forecast day played from a start of `n` bikes. A shut or
    silent station has a move of 0 and no target, range, anchors or curve.
    """

    station_state: StationState
    docks: int | None
    count: int | None
    target: int | None
    good_low: int | None
    good_high: int | None
    turned_away_at_count: float | None
    turned_away_at_target: float | None
    anchor_drain_more: int | None
    anchor_fill_more: int | None
    draft_move: int
    draft_rule: DraftRule
    curve: list[TurnedAway] | None


def play_day(start_count: int, docks: int, riders: Riders) -> TurnedAway:
    """Play one day's riders through a station that starts with `start_count` bikes.

    Hour by hour, the returns are added and the pickups taken off. A count that
    would drop below 0 means that many riders found no bike; a count that would
    pass `docks` means that many found no dock. Within one hour the two cancel
    out first: a bike brought back can serve a rider of the same hour, whatever
    the order they really came in.
    """
    count = float(start_count)
    no_bike = no_dock = 0.0
    for pickups, returns in zip(riders.pickups, riders.returns, strict=True):
        count += returns - pickups
        if count < 0:
            no_bike -= count
            count = 0.0
        elif count > docks:
            no_dock += count - docks
            count = float(docks)
    return TurnedAway(no_bike=no_bike, no_dock=no_dock)


def turned_away_curve(docks: int, riders: Riders) -> list[TurnedAway]:
    """The day played from every starting count: item `n` is a start of `n` bikes, 0 to `docks`."""
    return [play_day(start_count, docks, riders) for start_count in range(docks + 1)]


def lowest_point(curve: Sequence[TurnedAway], near: int) -> int:
    """The count that turns away the fewest riders; of several that tie, the one nearest `near`.

    Nearest means the fewest bikes to move. If one tied count below `near` and
    one above are equally near, the lower one wins.
    """
    lowest = min(point.total for point in curve)
    tied = [count for count, point in enumerate(curve) if point.total <= lowest + _TIE]
    return min(tied, key=lambda count: abs(count - near))


def good_range(curve: Sequence[TurnedAway]) -> tuple[int, int]:
    """The lowest and highest count within `GOOD_RANGE_RIDERS` of the curve's lowest point."""
    lowest = min(point.total for point in curve)
    good = [count for count, point in enumerate(curve) if point.total <= lowest + GOOD_RANGE_RIDERS]
    return good[0], good[-1]


def station_state(facts: StationFacts | None) -> StationState:
    """Whether a station can be planned for: open, flagged shut, or not reporting.

    Silent is a station with no row at the plan's clock, one that has not
    reported for over 24 hours, or one with no fresh count. It is checked first:
    the flags of a station that stopped reporting are as stale as its count.
    Shut is the feed's own word: not installed, not renting or not returning.
    """
    if facts is None or facts.is_dead or facts.bikes is None or facts.free_docks is None:
        return StationState.SILENT
    if not (facts.is_installed and facts.is_renting and facts.is_returning):
        return StationState.SHUT
    return StationState.OPEN


def draft_plan(
    facts: StationFacts | None,
    middle: Riders | None,
    *,
    drain_more: Riders | None = None,
    fill_more: Riders | None = None,
) -> Draft:
    """One station's draft: its target count for 06:00 and the truck move that gets it there.

    `middle` is the forecast day the plan is built on. `drain_more` and
    `fill_more` are two other days the forecast thinks possible (more pickups
    with fewer returns, and the reverse); each gives an anchor, a second target.
    The station holds `bikes + free_docks` bikes at most, so broken docks and
    broken bikes don't count as room.

    A shut or silent station gets a move of 0 and nothing else. No truck is sent
    either when the count is already within `GOOD_RANGE_RIDERS` of the lowest
    point. Raises ValueError for an open station with no forecast.
    """
    state = station_state(facts)
    if (
        state is StationState.SILENT
        or facts is None
        or facts.bikes is None
        or facts.free_docks is None
    ):
        # Whatever numbers a silent station last gave are stale: the plan keeps none.
        return _no_truck(StationState.SILENT, DraftRule.SILENT, docks=None, count=None)
    docks = facts.bikes + facts.free_docks
    count = facts.bikes
    if state is StationState.SHUT:
        return _no_truck(state, DraftRule.SHUT, docks=docks, count=count)
    if middle is None:
        raise ValueError("an open station has no forecast to plan from")

    curve = turned_away_curve(docks, middle)
    target = lowest_point(curve, near=count)
    good_low, good_high = good_range(curve)
    in_good_range = curve[count].total <= curve[target].total + GOOD_RANGE_RIDERS
    return Draft(
        station_state=state,
        docks=docks,
        count=count,
        target=target,
        good_low=good_low,
        good_high=good_high,
        turned_away_at_count=curve[count].total,
        turned_away_at_target=curve[target].total,
        anchor_drain_more=_anchor(docks, count, drain_more),
        anchor_fill_more=_anchor(docks, count, fill_more),
        draft_move=0 if in_good_range else target - count,
        draft_rule=DraftRule.IN_GOOD_RANGE if in_good_range else DraftRule.MOVE,
        curve=curve,
    )


def _no_truck(
    state: StationState, rule: DraftRule, *, docks: int | None, count: int | None
) -> Draft:
    """The draft of a station that gets no truck and no target."""
    return Draft(
        station_state=state,
        docks=docks,
        count=count,
        target=None,
        good_low=None,
        good_high=None,
        turned_away_at_count=None,
        turned_away_at_target=None,
        anchor_drain_more=None,
        anchor_fill_more=None,
        draft_move=0,
        draft_rule=rule,
        curve=None,
    )


def _anchor(docks: int, count: int, riders: Riders | None) -> int | None:
    """The target of another possible day, or None when the forecast doesn't give one."""
    if riders is None:
        return None
    return lowest_point(turned_away_curve(docks, riders), near=count)


def plan_hour_ends(plan_date: datetime.date) -> list[datetime.datetime]:
    """The END of each planned hour of `plan_date`, in UTC, oldest first.

    The hourly tables and the forecasts name an hour by its end, so these are
    their `ts` and `target_ts` values for the hours that start at 06:00 to 19:00
    in Paris.
    """
    first_end = datetime.datetime.combine(
        plan_date, datetime.time(FIRST_PLAN_HOUR + 1), tzinfo=PARIS
    ).astimezone(datetime.UTC)
    return [first_end + datetime.timedelta(hours=hour) for hour in range(PLAN_HOURS)]


def plan_date_for(as_of: datetime.datetime) -> datetime.date:
    """The Paris day a plan made at `as_of` is for: the next day to start, at 06:00.

    A plan made at 01:30 is for the same calendar day. One made after 06:00 is
    for the next day.
    """
    local = as_of.astimezone(PARIS)
    day_start = datetime.datetime.combine(
        local.date(), datetime.time(FIRST_PLAN_HOUR), tzinfo=PARIS
    )
    return local.date() if local <= day_start else local.date() + datetime.timedelta(days=1)
