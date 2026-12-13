"""The brief: what one run is told about its station before it starts.

Code works all of it out from data stamped before the run time, so the model
doesn't have to look any of it up. This file holds the facts and turns them
into text; `brief_facts.py` reads them from the database.
"""

import datetime
import zoneinfo
from collections.abc import Iterable, Sequence
from typing import Final, Literal

import pydantic

from velib.agent.review.plan_review.weather import weather_words

PARIS: Final = zoneinfo.ZoneInfo("Europe/Paris")
# The plan covers the hours that start from 06:00 to 19:00, Paris time.
FIRST_HOUR: Final = 6
LAST_HOUR: Final = 20
# How far a station counts as a neighbour, and how far the brief looks for shut stations.
NEIGHBOUR_METRES: Final = 300
SHUT_METRES: Final = 600

_WEEKDAYS: Final = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
_MONTHS: Final = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)
_SCORE_NAMES: Final = (
    ("as_it_was", "as it was, no truck"),
    ("draft", "the draft"),
    ("final", "the final plan"),
    ("perfect", "the best start count, known only afterwards"),
)
# The plan code's rule names, in words. A name not listed here is shown as it is.
_RULES: Final = (
    ("move", "the count at 01:30 is outside the good range, so the draft moves it to the target"),
    ("in_good_range", "the count at 01:30 is already in the good range, so the draft is no truck"),
)
_KNOWS: Final = """\
Given to the forecast: this station's past pick-ups, returns and bikes available; the weekend \
and holiday rows of the calendar; tomorrow's weather forecast, shown above; and whether this \
station was shut and how many stations within 300 m were shut at the run time, carried through \
tomorrow.

Not given to the forecast: news; why a station is shut; a closure that has not started yet; \
and a dead station whose flags are on.

To correct for something the forecast was given, show past days where it missed the same way."""


class _Fact(pydantic.BaseModel):
    """A part of the brief: read-only once built."""

    model_config = pydantic.ConfigDict(frozen=True)


class ClockFacts(_Fact):
    """When the run is, and the day it plans."""

    run_time: datetime.datetime
    plan_date: datetime.date
    day_type: str
    is_public_holiday: bool
    is_school_holiday: bool


class StationFacts(_Fact):
    """The station under review. `docks` and `count_at_0130` bound the move."""

    station_id: int
    name: str
    area_name: str | None
    latitude: float
    longitude: float
    docks: int
    count_at_0130: int


class Neighbour(_Fact):
    """A station within 300 metres, and whether it was shut at the run time."""

    station_id: int
    name: str
    distance_m: float
    is_shut: bool


class ShutStation(_Fact):
    """A nearby station that was shut at the run time.

    `shut_since` is the first check of its unbroken shut spell; None if it was
    already shut at the first check the data holds.
    """

    station_id: int
    name: str
    distance_m: float
    shut_since: datetime.datetime | None


class WeatherHour(_Fact):
    """The weather forecast for the hour that starts at `paris_hour` on the planned day."""

    paris_hour: int
    weather_code: int | None
    rain_mm: float | None
    temperature_c: float | None
    wind_kmh: float | None


class WeatherFacts(_Fact):
    """The weather forecast as it stood at the run time, at the station's grid point."""

    point: int | None
    fetched_at: datetime.datetime | None
    hours: list[WeatherHour]


class Levels(_Fact):
    """One forecast value at its low (10%), middle (50%) and high (90%) levels."""

    low: float | None
    middle: float | None
    high: float | None


class ForecastHour(_Fact):
    """The riders forecast for the hour that starts at `paris_hour` on the planned day."""

    paris_hour: int
    pickups: Levels
    returns: Levels


class DraftFacts(_Fact):
    """The draft code made for this station, with its two curve numbers and two anchors."""

    target: int | None
    good_low: int | None
    good_high: int | None
    draft_move: int
    draft_rule: str
    turned_away_at_count: float | None
    turned_away_at_target: float | None
    anchor_drain_more: int | None
    anchor_fill_more: int | None


class PastDay(_Fact):
    """One earlier day of the same weekday: what happened from 06:00 to 20:00, and the forecast.

    `hidden_hours` counts the hours whose demand could not be seen; they are not
    in `pickups` or `returns`.
    """

    day: datetime.date
    pickups: float | None
    returns: float | None
    hidden_hours: int
    forecast_pickups: float | None
    forecast_returns: float | None


class ForecastMiss(_Fact):
    """How the forecast did on one target at this station over the 7 days before the run."""

    target: Literal["pickups", "returns"]
    hours: int
    mean_actual: float
    mean_forecast: float
    mean_abs_miss: float


class PlanScoreLine(_Fact):
    """What one start count of a past plan cost: riders turned away from 06:00 to 20:00."""

    which: str
    start_count: int
    turned_away: float


class LastPlan(_Fact):
    """The latest earlier plan of this station that has been scored."""

    plan_date: datetime.date
    review: str
    final_move: int | None
    scores: list[PlanScoreLine]


class ClosureRecord(_Fact):
    """What past nights with a shut station nearby did to the planned stations."""

    nights: int
    stations: int
    fine: int
    fewer: int
    more: int


class BriefFacts(_Fact):
    """Everything one run is told about its station."""

    clock: ClockFacts
    station: StationFacts
    neighbours: list[Neighbour]
    shut_nearby: list[ShutStation]
    weather: WeatherFacts
    forecast: list[ForecastHour]
    draft: DraftFacts
    same_weekdays: list[PastDay]
    misses: list[ForecastMiss]
    last_plan: LastPlan | None
    closures: ClosureRecord | None


def _utc(moment: datetime.datetime) -> str:
    """`moment` as the brief and the queries write a time: 2026-11-28 00:30+00."""
    return moment.astimezone(datetime.UTC).strftime("%Y-%m-%d %H:%M+00")


def _number(value: float | None, places: int = 1) -> str:
    """`value` at `places` decimals, or "not known"."""
    return "not known" if value is None else f"{value:.{places}f}"


def _whole(value: int | None) -> str:
    """A whole number, or "not known"."""
    return "not known" if value is None else str(value)


def _hour(paris_hour: int) -> str:
    """The clock time an hour starts at: 06:00."""
    return f"{paris_hour:02d}:00"


def _yes_no(flag: bool) -> str:
    """A flag in a word."""
    return "yes" if flag else "no"


def _bikes(count: int) -> str:
    """A count of bikes in words: 1 bike, 4 bikes."""
    return f"{count} bike" if count == 1 else f"{count} bikes"


def move_words(move: int) -> str:
    """A move with its meaning: "-4 (take 4 bikes away)", "+6 (bring 6 bikes in)", "0 (no truck)"."""
    if move > 0:
        return f"+{move} (bring {_bikes(move)} in)"
    if move < 0:
        return f"{move} (take {_bikes(-move)} away)"
    return "0 (no truck)"


def _table(header: Sequence[str], rows: Iterable[Sequence[str]]) -> str:
    """A Markdown table; a `|` inside a cell would break it, so it becomes `/`."""
    lines = [header, ["---"] * len(header), *rows]
    return "\n".join(
        "| " + " | ".join(cell.replace("|", "/") for cell in line) + " |" for line in lines
    )


def _clock(clock: ClockFacts) -> str:
    """The run time, the planned day, and the planned hours as a filter on `ts`."""
    day = clock.plan_date
    run_time_paris = clock.run_time.astimezone(PARIS)
    first = datetime.datetime.combine(day, datetime.time(FIRST_HOUR), PARIS)
    last = datetime.datetime.combine(day, datetime.time(LAST_HOUR), PARIS)
    return (
        f"- Run time: timestamptz '{_utc(clock.run_time)}' ({run_time_paris:%H:%M} in Paris). "
        "Nothing after this moment is known. In SQL, write now() for it: now() is fixed to this "
        "moment.\n"
        f"- Day planned: {_WEEKDAYS[day.weekday()]} {day.day} {_MONTHS[day.month - 1]} {day.year} "
        f"({day.isoformat()}). Day type: {clock.day_type}. "
        f"Public holiday: {_yes_no(clock.is_public_holiday)}. "
        f"School holiday: {_yes_no(clock.is_school_holiday)}.\n"
        f"- The plan covers {_hour(FIRST_HOUR)} to {_hour(LAST_HOUR)}, Paris time, on that day. "
        f"As a filter on an hourly `ts` that is ts > timestamptz '{_utc(first)}' AND "
        f"ts <= timestamptz '{_utc(last)}', "
        "because `ts` is the END of an hour, in UTC."
    )


def _station(station: StationFacts) -> str:
    """The station's name, place, docks and count, and the moves that fit."""
    place = station.area_name or "district not known"
    return (
        f"- {station.name} (station_id {station.station_id}), in {place}, at "
        f"latitude {station.latitude}, longitude {station.longitude}.\n"
        f"- Docks: {station.docks}. Bikes at 01:30: {station.count_at_0130}. So a move must lie "
        f"between -{station.count_at_0130} and +{station.docks - station.count_at_0130}."
    )


def _neighbours(neighbours: Sequence[Neighbour], shut_nearby: Sequence[ShutStation]) -> str:
    """The stations within 300 m, then the nearest shut ones."""
    if neighbours:
        near = (
            f"Stations within {NEIGHBOUR_METRES} m, and their state at the run time:\n\n"
            + _table(
                ("station_id", "name", "metres away", "state"),
                (
                    (
                        str(each.station_id),
                        each.name,
                        f"{each.distance_m:.0f}",
                        "shut" if each.is_shut else "open",
                    )
                    for each in neighbours
                ),
            )
        )
    else:
        near = f"No station lies within {NEIGHBOUR_METRES} m."
    if shut_nearby:
        shut = f"Stations within {SHUT_METRES} m that are shut at the run time:\n\n" + _table(
            ("station_id", "name", "metres away", "shut since (UTC)"),
            (
                (
                    str(each.station_id),
                    each.name,
                    f"{each.distance_m:.0f}",
                    _utc(each.shut_since) if each.shut_since else "before the data starts",
                )
                for each in shut_nearby
            ),
        )
    else:
        shut = f"No station within {SHUT_METRES} m is shut at the run time."
    return f"{near}\n\n{shut}"


def _weather(weather: WeatherFacts) -> str:
    """The weather forecast per planned hour, with the sky in words."""
    if weather.point is None:
        return "This station has no weather grid point."
    point = f"Grid point: {weather.point} (filter weather tables on `point = {weather.point}`)."
    if weather.fetched_at is None or not weather.hours:
        return f"{point} No weather forecast fetched before the run time covers these hours."
    return (
        f"{point} The forecast below was fetched at {_utc(weather.fetched_at)}, the newest before "
        "the run time. The forecast of riders was given this weather.\n\n"
        + _table(
            ("Paris hour starting", "sky", "rain, mm", "temperature, °C", "wind, km/h"),
            (
                (
                    _hour(hour.paris_hour),
                    weather_words(hour.weather_code),
                    _number(hour.rain_mm),
                    _number(hour.temperature_c),
                    _number(hour.wind_kmh, 0),
                )
                for hour in weather.hours
            ),
        )
    )


def _three(levels: Levels) -> tuple[float | None, float | None, float | None]:
    """The three levels in the order the table shows them."""
    return levels.low, levels.middle, levels.high


def _middle_total(levels: Iterable[Levels]) -> str:
    """The middle level added over the hours that have one."""
    return f"{sum(level.middle for level in levels if level.middle is not None):.1f}"


def _forecast(forecast: Sequence[ForecastHour]) -> str:
    """Pick-ups and returns per planned hour at three levels, and the middle level's total."""
    if not forecast:
        return "No forecast was saved for this station's hours."
    missing = sum(hour.pickups.middle is None or hour.returns.middle is None for hour in forecast)
    total = (
        f"Middle level, {_hour(FIRST_HOUR)} to {_hour(LAST_HOUR)}: "
        f"{_middle_total(hour.pickups for hour in forecast)} pick-ups, "
        f"{_middle_total(hour.returns for hour in forecast)} returns."
    )
    if missing:
        total += f" {missing} of the hours above lack a middle value and are not in these sums."
    return (
        "Riders expected in each hour of the planned day, at the low (10%), middle (50%) and high "
        "(90%) levels of the forecast. The low and high levels show how sure the forecast is.\n\n"
        + _table(
            (
                "Paris hour starting",
                "pick-ups low",
                "pick-ups middle",
                "pick-ups high",
                "returns low",
                "returns middle",
                "returns high",
            ),
            (
                (
                    _hour(hour.paris_hour),
                    *(_number(value) for value in _three(hour.pickups)),
                    *(_number(value) for value in _three(hour.returns)),
                )
                for hour in forecast
            ),
        )
        + f"\n\n{total}"
    )


def _draft(station: StationFacts, draft: DraftFacts) -> str:
    """The draft's target, range and move, and what the move is worth."""
    return (
        f"- Bikes at 01:30: {station.count_at_0130}. Target at 06:00: {_whole(draft.target)}. "
        f"Good range: {_whole(draft.good_low)} to {_whole(draft.good_high)}.\n"
        f"- Draft move: {move_words(draft.draft_move)}. Rule: {dict(_RULES).get(draft.draft_rule, draft.draft_rule)}.\n"
        f"- Riders turned away from {_hour(FIRST_HOUR)} to {_hour(LAST_HOUR)} if the forecast is "
        f"right, with the {station.count_at_0130} bikes it holds now: "
        f"{_number(draft.turned_away_at_count)}. And at the target of {_whole(draft.target)}: "
        f"{_number(draft.turned_away_at_target)}.\n"
        "- If the two numbers are close, a change gains little. `plan_curves` holds the same "
        "number for every other start count of this plan."
    )


def _anchor(count: int | None) -> str:
    """One anchor as a count to aim at."""
    return "not known" if count is None else f"aim at {_bikes(count)} at 06:00"


def _anchors(draft: DraftFacts) -> str:
    """The two counts to aim at when the day will differ from the forecast."""
    return (
        "Counts to aim at if you change the move:\n"
        f"- If the day drains more than the forecast says: {_anchor(draft.anchor_drain_more)}.\n"
        f"- If the day fills more than the forecast says: {_anchor(draft.anchor_fill_more)}."
    )


def _same_weekdays(weekday: str, days: Sequence[PastDay]) -> str:
    """The last few days of the planned day's weekday: what happened and what was forecast."""
    if not days:
        return f"No earlier {weekday} is in the data for this station."
    title = (
        f"The last {weekday} here" if len(days) == 1 else f"The last {len(days)} {weekday}s here"
    )
    return (
        f"{title}, riders from {_hour(FIRST_HOUR)} to {_hour(LAST_HOUR)}. A hidden hour is one "
        "whose demand could not be seen, so it is in no sum. The forecast columns are the "
        "middle level.\n\n"
        + _table(
            ("day", "pick-ups", "returns", "hidden hours", "forecast pick-ups", "forecast returns"),
            (
                (
                    day.day.isoformat(),
                    _number(day.pickups),
                    _number(day.returns),
                    str(day.hidden_hours),
                    "none saved" if day.forecast_pickups is None else _number(day.forecast_pickups),
                    "none saved" if day.forecast_returns is None else _number(day.forecast_returns),
                )
                for day in days
            ),
        )
    )


def _misses(misses: Sequence[ForecastMiss]) -> str:
    """How far the forecast was from what happened, per target."""
    if not misses:
        return "No forecast for this station has been scored in the 7 days before the run."
    names = {"pickups": "Pick-ups", "returns": "Returns"}
    return "\n".join(
        f"- {names[miss.target]}, {miss.hours} hours scored: {miss.mean_actual:.1f} an hour "
        f"happened, {miss.mean_forecast:.1f} an hour were forecast. The forecast was off by "
        f"{miss.mean_abs_miss:.1f} an hour on average."
        for miss in misses
    )


def _last_plan(plan: LastPlan | None) -> str:
    """What each start count of the last scored plan cost."""
    if plan is None:
        return "No earlier plan for this station has been scored yet."
    final_move = "not known" if plan.final_move is None else f"{plan.final_move:+d}"
    by_name = {line.which: line for line in plan.scores}
    return (
        f"The plan for {plan.plan_date.isoformat()} (review: {plan.review}, final move "
        f"{final_move}). Riders turned away from {_hour(FIRST_HOUR)} to {_hour(LAST_HOUR)}, "
        "counted afterwards from what happened:\n\n"
        + _table(
            ("start", "bikes at 06:00", "riders turned away"),
            (
                (words, str(by_name[which].start_count), _number(by_name[which].turned_away))
                for which, words in _SCORE_NAMES
                if which in by_name
            ),
        )
    )


def _closures(record: ClosureRecord | None) -> str:
    """What nights with a shut station nearby did to the planned stations."""
    if record is None:
        return f"No night with a shut station within {NEIGHBOUR_METRES} m has been scored yet."
    stations = "1 station-night" if record.stations == 1 else f"{record.stations} station-nights"
    nights = "1 night" if record.nights == 1 else f"{record.nights} nights"
    return (
        f"{stations} over {nights} with a shut station within {NEIGHBOUR_METRES} m: "
        f"{record.fine} fine with the draft, {record.fewer} needed fewer bikes, {record.more} "
        "needed more bikes. A station-night is one planned station on one past night. Check "
        "this station's own past closure days in SQL before you pick a direction."
    )


def _track_record(facts: BriefFacts) -> str:
    """How much to trust the draft here: four short histories."""
    weekday = _WEEKDAYS[facts.clock.plan_date.weekday()]
    parts = (
        ("Same weekday", _same_weekdays(weekday, facts.same_weekdays)),
        ("The forecast's misses here", _misses(facts.misses)),
        ("The last plan", _last_plan(facts.last_plan)),
        ("Past closures nearby", _closures(facts.closures)),
    )
    return "\n\n".join(f"### {heading}\n\n{body}" for heading, body in parts)


def render_brief(facts: BriefFacts) -> str:
    """The brief as the text the model reads: nine parts, in the order the design lists them."""
    parts = (
        ("The clock", _clock(facts.clock)),
        ("The station", _station(facts.station)),
        ("Its neighbours", _neighbours(facts.neighbours, facts.shut_nearby)),
        ("Its weather", _weather(facts.weather)),
        ("The forecast", _forecast(facts.forecast)),
        ("The draft", _draft(facts.station, facts.draft)),
        ("Two anchors", _anchors(facts.draft)),
        ("What the forecast already knows", _KNOWS),
        ("The track record", _track_record(facts)),
    )
    title = (
        f"# Brief: station {facts.station.station_id}, plan for {facts.clock.plan_date.isoformat()}"
    )
    return "\n\n".join([title, *(f"## {heading}\n\n{body}" for heading, body in parts)]) + "\n"
