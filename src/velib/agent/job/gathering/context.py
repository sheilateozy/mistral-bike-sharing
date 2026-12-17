"""Puts one station's facts together for its run, from what the job read and worked out.

No database here: `run.py` reads, `needs` and `anomaly` work out, and this turns
it all into the `StationFacts` the station task renders as the "Context".
Paris times name the START of an hour; the database names an hour by its end.
"""

import datetime
import decimal
import re
import zoneinfo
from collections.abc import Mapping, Sequence
from typing import Final

from velib.agent import tables
from velib.agent.job.choosing import anomaly, needs
from velib.agent.job.gathering import inputs
from velib.agent.job.gathering.readers import CalendarHour, UsualHour
from velib.agent.job.gathering.weather import weather_words
from velib.agent.review.station import facts
from velib.shared.models import StationHour

PARIS: Final = zoneinfo.ZoneInfo("Europe/Paris")
HOUR: Final = datetime.timedelta(hours=1)
STEPS: Final = 3
NEED_LEVELS: Final = (decimal.Decimal("0.10"), decimal.Decimal("0.50"), decimal.Decimal("0.90"))
ANOMALY_LEVELS: Final = (anomaly.LOW, anomaly.MIDDLE, anomaly.HIGH)

# A Paris station's code is its arrondissement, 1 to 20, then three digits: "6022" is
# in the 6th. Suburbs' codes start with other numbers, such as 21 or 92.
_CODE: Final = re.compile(r"([1-9][0-9]?)([0-9]{3})")
ARRONDISSEMENTS: Final = range(1, 21)

type Usual = Mapping[tuple[int, int, bool], UsualHour]
type Calendar = Mapping[datetime.datetime, CalendarHour]


def paris_start(hour_end: datetime.datetime) -> str:
    """The Paris clock time an hour starts at, such as "14:00", from the hour's end in UTC."""
    return (hour_end - HOUR).astimezone(PARIS).strftime("%H:%M")


def paris_moment(moment: datetime.datetime) -> str:
    """A moment as Paris time with its day, such as "Mon 1 Dec 14:00"."""
    local = moment.astimezone(PARIS)
    return f"{local:%a} {local.day} {local:%b %H:%M}"


def arrondissement(station_code: str) -> int | None:
    """The arrondissement a station's code starts with; None when it names none, as a suburb's."""
    found = _CODE.fullmatch(station_code)
    if found is None:
        return None
    number = int(found.group(1))
    return number if number in ARRONDISSEMENTS else None


def by_when_choices(clock: datetime.datetime) -> list[str]:
    """The Paris start times of the hours ending t+1, t+2 and t+3: the clock hours t to t+2."""
    return [paris_start(clock + step * HOUR) for step in range(1, STEPS + 1)]


def by_when_label(clock: datetime.datetime, by_when_step: int | None) -> str | None:
    """ "now" for step 0, else the Paris start time of that step's hour; None for no deadline."""
    if by_when_step is None:
        return None
    if by_when_step == 0:
        return "now"
    return by_when_choices(clock)[by_when_step - 1]


def _three(
    levels: Mapping[decimal.Decimal, float], which: tuple[decimal.Decimal, ...]
) -> facts.ThreeLevels:
    """Three levels of one forecast step, as low, middle and high."""
    low, middle, high = (levels[level] for level in which)
    return facts.ThreeLevels(low=low, middle=middle, high=high)


def _usual(
    usual: Usual, calendar: Calendar, station_id: int, hour_end: datetime.datetime
) -> UsualHour | None:
    """The usual riders of the station in the hour ending at `hour_end`, or None."""
    day = calendar.get(hour_end)
    if day is None:
        return None
    return usual.get((station_id, day.paris_hour, day.working_day))


def proposal(clock: datetime.datetime, need: needs.Need | None) -> facts.Proposal:
    """Code's proposal for the run: the need list's move, or "no move" for an anomaly-only station."""
    if need is None or need.direction is None or need.bikes_needed is None:
        return facts.Proposal(direction=None, bikes_needed=0, by_when=None)
    return facts.Proposal(
        direction=need.direction,
        bikes_needed=need.bikes_needed,
        by_when=by_when_label(clock, need.by_when_step) if need.bikes_needed > 0 else None,
    )


def anomaly_facts(
    *,
    kind: anomaly.Kind,
    station_id: int,
    clock: datetime.datetime,
    rows: Mapping[tuple[int, datetime.datetime], StationHour],
    levels_made_3h_before: inputs.RunLevels,
    usual: Usual,
    calendar: Calendar,
) -> facts.AnomalyFacts:
    """The three hours that just ended, oldest first, for a station whose anomaly was sent."""
    forecast = levels_made_3h_before[station_id]
    hours = []
    for step, back in enumerate((2, 1, 0)):
        hour_end = clock - back * HOUR
        row = rows[station_id, hour_end]
        typical = _usual(usual, calendar, station_id, hour_end)
        hours.append(
            facts.AnomalyHour(
                paris_start=paris_start(hour_end),
                pickups=row.pickups or 0,
                returns=row.returns or 0,
                forecast_pickups=_three(forecast[tables.Target.PICKUPS][step], ANOMALY_LEVELS),
                forecast_returns=_three(forecast[tables.Target.RETURNS][step], ANOMALY_LEVELS),
                usual_pickups=typical.pickups if typical else None,
                usual_returns=typical.returns if typical else None,
                bikes=row.bikes,
                free_docks=row.docks,
                minutes_full=row.readings_full,
                minutes_empty=row.readings_empty,
            )
        )
    return facts.AnomalyFacts(kind=kind, hours=hours)


def station_facts(
    *,
    clock: datetime.datetime,
    station_id: int,
    place: inputs.Place | None,
    row: StationHour,
    need: needs.Need,
    on_need_list: bool,
    levels: inputs.RunLevels,
    usual: Usual,
    calendar: Calendar,
    hours_since_last_trip: int | None,
    weather: Sequence[inputs.WeatherStep],
    earlier: Sequence[facts.EarlierAnswer],
    anomaly: facts.AnomalyFacts | None,
) -> facts.StationFacts:
    """Everything one station's run is told at the start.

    `need` is what code worked out for the station even when it is not on the
    list (an anomaly-only station), for its chances and forecast; its proposal is
    then "no move". `row` is the station's row ending at the clock, with a reading.
    `place` is the station's row in `public.stations`, None when it has none.
    """
    forecast = levels[station_id]
    steps = []
    for step in range(1, STEPS + 1):
        hour_end = clock + step * HOUR
        typical = _usual(usual, calendar, station_id, hour_end)
        chance = need.steps[step - 1]
        steps.append(
            facts.StepFacts(
                step=step,
                paris_start=paris_start(hour_end),
                chance_full=chance.chance_full,
                chance_empty=chance.chance_empty,
                bikes=_three(forecast[tables.Target.BIKES_AVAILABLE][step - 1], NEED_LEVELS),
                pickups=_three(forecast[tables.Target.PICKUPS][step - 1], NEED_LEVELS),
                returns=_three(forecast[tables.Target.RETURNS][step - 1], NEED_LEVELS),
                pickups_average=need.pickups_average[step - 1],
                returns_average=need.returns_average[step - 1],
                usual_pickups=typical.pickups if typical else None,
                usual_returns=typical.returns if typical else None,
            )
        )
    local = clock.astimezone(PARIS)
    today = calendar.get(clock + HOUR)
    working = today.working_day if today is not None else local.isoweekday() <= 5
    return facts.StationFacts(
        clock=clock,
        paris_time=f"{local:%H:%M}",
        paris_date=f"{local:%A} {local.day} {local:%B %Y}",
        weekday=f"{local:%A}",
        day_kind="working day" if working else "weekend or holiday",
        on_need_list=on_need_list,
        anomaly_fired=anomaly is not None,
        station_id=station_id,
        name=place.name if place is not None else str(station_id),
        latitude=place.latitude if place is not None else None,
        longitude=place.longitude if place is not None else None,
        arrondissement=arrondissement(place.station_code) if place is not None else None,
        bikes_now=need.bikes_now or 0,
        docks=need.docks or 0,
        proposal=proposal(clock, need) if on_need_list else proposal(clock, None),
        steps=steps,
        state=facts.StationState(
            renting=row.is_renting,
            returning=row.is_returning,
            installed=row.is_installed,
            dead=row.is_dead,
            hours_since_last_trip=hours_since_last_trip,
        ),
        weather=[
            facts.WeatherHour(
                paris_start=paris_start(hour.hour_end),
                words=weather_words(hour.code),
                rain_mm=hour.rain_mm,
                temperature_c=hour.temperature_c,
                wind_kmh=hour.wind_kmh,
            )
            for hour in weather
        ],
        earlier=list(earlier),
        anomaly=anomaly,
        by_when_choices=by_when_choices(clock),
    )
