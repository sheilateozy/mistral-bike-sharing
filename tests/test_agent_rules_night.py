"""The rules-based night, end to end on a tiny database: forecast, plan, then the scores."""

import datetime

import sqlalchemy

from tests.agent_rows import (
    HOUR,
    SessionFactory,
    save,
    save_calendar,
    station_hour,
    station_status,
    stepping_clock,
    utc,
)
from velib.agent import plan, rules_night, scoring
from velib.agent.tables import ForecastScore, Plan
from velib.models import StationHour, StationStatus

STATION = 213688169
MONDAY = datetime.date(2026, 12, 7)
HOURS = plan.plan_hour_ends(MONDAY)
# 01:30 in Paris on that Monday.
AS_OF = utc(12, 7, 0, 30)
THREE_DAYS = datetime.timedelta(days=3)


async def test_a_replayed_night_goes_from_history_to_a_plan_to_its_scores(
    session_factory: SessionFactory,
) -> None:
    await save_calendar(session_factory, datetime.date(2026, 11, 30), 9)
    friday = [station_hour(STATION, hour_end - THREE_DAYS) for hour_end in HOURS]
    monday = [station_hour(STATION, hour_end) for hour_end in HOURS]
    # Friday: 6 pickups in the first planned hour. The Monday being planned: 8.
    friday[0]["pickups"] = 6
    monday[0]["pickups"] = 8
    await save(session_factory, StationHour, friday + monday)
    await save(
        session_factory,
        StationStatus,
        [
            # 2 bikes in 10 docks at 01:30, and 3 bikes at 06:00 with no truck.
            station_status(STATION, AS_OF, bikes=2, docks=8),
            station_status(STATION, HOURS[0] - HOUR, bikes=3, docks=7),
        ],
    )

    ladder = await rules_night.replay(
        session_factory,
        station_ids=(STATION,),
        plan_dates=[MONDAY],
        label="tiny",
        fill=scoring.Fill.PER_MINUTE_SERVED,
        clock=stepping_clock(utc(12, 14)),
    )

    async with session_factory() as session:
        saved = (await session.scalars(sqlalchemy.select(Plan))).one()
        forecast_scores = await session.scalar(
            sqlalchemy.select(sqlalchemy.func.count()).select_from(ForecastScore)
        )
    # The forecast says 6 riders, so the draft takes the station from 2 bikes to 6.
    assert (saved.run_kind, saved.label, saved.as_of) == ("replay", "tiny", AS_OF)
    assert (saved.target, saved.draft_move) == (6, 4)
    # 8 riders came. With 3 bikes 5 found none; with the draft's 6, 2; with 8, nobody.
    assert ladder == [
        rules_night.DayLadder(
            plan_date=MONDAY,
            stations=1,
            turned_away={"as_it_was": 5.0, "draft": 2.0, "perfect": 0.0},
            bikes_moved=4,
            stops=1,
        )
    ]
    # Every forecast hour that happened is scored: 14 hours of pickups and of returns.
    assert forecast_scores == 28
