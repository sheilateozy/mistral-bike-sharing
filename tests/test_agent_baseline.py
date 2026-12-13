"""The rules-based forecast: the same hour on the same kind of day, averaged over the past."""

import datetime
import decimal

import sqlalchemy

from tests.agent_rows import (
    HOUR,
    SessionFactory,
    save,
    save_calendar,
    station_hour,
    stepping_clock,
    utc,
)
from velib.agent import baseline
from velib.agent.tables import Forecast, ForecastRun, RunKind
from velib.models import StationHour

STATION = 213688169
OTHER = 4294967301
# Monday 7 December 2026, 01:30 in Paris.
MONDAY_0130 = utc(12, 7, 0, 30)
RUN_STARTED = utc(12, 7, 0, 31)


def nine_oclock(day: int, month: int = 12) -> datetime.datetime:
    """The END, in UTC, of the hour that starts at 08:00 in Paris on a 2026 winter day."""
    return utc(month, day, 8)


async def run_baseline(
    session_factory: SessionFactory,
    as_of: datetime.datetime = MONDAY_0130,
    stations: tuple[int, ...] = (STATION,),
) -> dict[tuple[int, str, datetime.datetime], float]:
    """Run the baseline and return what it saved: (station, target, hour end) -> value."""
    run_id = await baseline.write_baseline_forecast(
        session_factory,
        station_ids=stations,
        as_of=as_of,
        run_kind=RunKind.LIVE,
        label=None,
        clock=stepping_clock(RUN_STARTED),
    )
    async with session_factory() as session:
        found = await session.execute(
            sqlalchemy.select(Forecast).where(Forecast.forecast_run_id == run_id)
        )
        return {(row.station_id, row.target, row.target_ts): row.value for row in found.scalars()}


async def test_the_forecast_is_the_mean_of_the_same_hour_on_past_days_of_the_same_kind(
    session_factory: SessionFactory,
) -> None:
    await save_calendar(session_factory, datetime.date(2026, 11, 30), 9)
    await save(
        session_factory,
        StationHour,
        [
            # Working days: Wednesday 2, Thursday 3 and Friday 4 December.
            station_hour(STATION, nine_oclock(2), pickups=4, returns=1),
            station_hour(STATION, nine_oclock(3), pickups=8, returns=2),
            station_hour(STATION, nine_oclock(4), pickups=9, returns=6),
            # The weekend: Saturday 5 and Sunday 6 December.
            station_hour(STATION, nine_oclock(5), pickups=20, returns=30),
            station_hour(STATION, nine_oclock(6), pickups=30, returns=40),
            # Another hour of a working day, and another station.
            station_hour(STATION, nine_oclock(4) + HOUR, pickups=100, returns=100),
            station_hour(OTHER, nine_oclock(4), pickups=50, returns=50),
        ],
    )

    forecast = await run_baseline(session_factory)

    assert forecast[STATION, "pickups", nine_oclock(7)] == 7.0
    assert forecast[STATION, "returns", nine_oclock(7)] == 3.0
    assert forecast[STATION, "pickups", nine_oclock(7) + HOUR] == 100.0


async def test_a_saturday_a_sunday_and_a_public_holiday_are_one_kind_of_day(
    session_factory: SessionFactory,
) -> None:
    armistice = datetime.date(2026, 11, 11)
    await save_calendar(session_factory, datetime.date(2026, 11, 9), 30, holidays=[armistice])
    await save(
        session_factory,
        StationHour,
        [
            station_hour(STATION, nine_oclock(11, month=11), pickups=3),  # the holiday, a Wednesday
            station_hour(STATION, nine_oclock(14, month=11), pickups=6),  # a Saturday
            station_hour(STATION, nine_oclock(15, month=11), pickups=9),  # a Sunday
            station_hour(STATION, nine_oclock(12, month=11), pickups=50),  # a working Thursday
        ],
    )

    # Saturday 5 December, 01:30 in Paris.
    forecast = await run_baseline(session_factory, as_of=utc(12, 5, 0, 30))

    assert forecast[STATION, "pickups", nine_oclock(5)] == 6.0


async def test_a_hidden_hour_is_left_out_and_a_partly_seen_hour_is_scaled_up(
    session_factory: SessionFactory,
) -> None:
    await save_calendar(session_factory, datetime.date(2026, 11, 30), 9)
    await save(
        session_factory,
        StationHour,
        [
            # Empty for 20 of 60 minutes: under the 45-minute bar, so its 0 pickups don't count.
            station_hour(STATION, nine_oclock(2), pickups=0, readings_empty=20),
            # Empty for 10 minutes: 5 pickups in 50 minutes count as 6 in the hour.
            station_hour(STATION, nine_oclock(3), pickups=5, readings_empty=10),
            station_hour(STATION, nine_oclock(4), pickups=10),
            # Full for 20 minutes: the returns are hidden, the pickups are not.
            station_hour(STATION, nine_oclock(1), pickups=8, returns=0, readings_full=20),
            station_hour(STATION, nine_oclock(30, month=11), returns=7),
        ],
    )

    forecast = await run_baseline(session_factory)

    # Pickups: (6 + 10 + 8 + 0) / 4. Returns: every hour but the full one, (0 + 0 + 0 + 7) / 4.
    assert forecast[STATION, "pickups", nine_oclock(7)] == 6.0
    assert forecast[STATION, "returns", nine_oclock(7)] == 1.75


async def test_only_hours_stamped_at_or_before_the_runs_clock_are_used(
    session_factory: SessionFactory,
) -> None:
    await save_calendar(session_factory, datetime.date(2026, 11, 30), 9)
    as_of = nine_oclock(3)
    await save(
        session_factory,
        StationHour,
        [
            station_hour(STATION, nine_oclock(2), pickups=4),
            # Stamped exactly at the run's clock: used.
            station_hour(STATION, as_of, pickups=6),
            # The day after the run: never seen by it.
            station_hour(STATION, nine_oclock(4), pickups=500),
        ],
    )

    forecast = await run_baseline(session_factory, as_of=as_of)

    assert forecast[STATION, "pickups", nine_oclock(4)] == 5.0


async def test_a_run_covers_the_next_24_hours_for_both_targets_at_the_middle_level(
    session_factory: SessionFactory,
) -> None:
    await save_calendar(session_factory, datetime.date(2026, 11, 30), 9)
    # One seen hour of history for every Paris clock hour of Friday 4 December: the hour
    # that starts at `hour` in Paris ends at `hour` in UTC.
    friday = utc(12, 4, 0)
    await save(
        session_factory,
        StationHour,
        [
            station_hour(station, friday + hour * HOUR, pickups=hour, returns=2 * hour)
            for hour in range(24)
            for station in (STATION, OTHER)
        ],
    )

    run_id = await baseline.write_baseline_forecast(
        session_factory,
        station_ids=(STATION, OTHER),
        as_of=MONDAY_0130,
        run_kind=RunKind.REPLAY,
        label="rules 22 days",
        clock=stepping_clock(RUN_STARTED),
    )

    async with session_factory() as session:
        run = await session.get_one(ForecastRun, run_id)
        rows = (
            await session.scalars(
                sqlalchemy.select(Forecast)
                .where(Forecast.station_id == STATION)
                .order_by(Forecast.target, Forecast.target_ts)
            )
        ).all()
        others = await session.scalar(
            sqlalchemy.select(sqlalchemy.func.count())
            .select_from(Forecast)
            .where(Forecast.station_id == OTHER)
        )
    assert (run.source, run.model, run.status) == ("baseline", "same_hour_same_kind_of_day", "ok")
    assert (run.as_of, run.run_kind, run.label) == (MONDAY_0130, "replay", "rules 22 days")
    assert (run.started_at, run.finished_at) == (
        RUN_STARTED,
        RUN_STARTED + datetime.timedelta(seconds=1),
    )
    assert run.settings == {"targets": ["pickups", "returns"], "hours": 24, "levels": ["0.50"]}
    # 01:30 in Paris: the last hour that had ended is 00:00 to 01:00, so hour 1 ends at 02:00.
    first_end = utc(12, 7, 1)
    assert [(row.target, row.target_ts, row.hours_ahead) for row in rows] == [
        (target, first_end + step * HOUR, step + 1)
        for target in ("pickups", "returns")
        for step in range(24)
    ]
    assert {(row.source, row.as_of, row.run_kind, row.level) for row in rows} == {
        ("baseline", MONDAY_0130, "replay", decimal.Decimal("0.50"))
    }
    # Monday's hour that ends at 08:00 UTC is Friday's hour 8: 8 pickups and 16 returns.
    by_key = {(row.target, row.target_ts): row.value for row in rows}
    assert by_key["pickups", nine_oclock(7)] == 8.0
    assert by_key["returns", nine_oclock(7)] == 16.0
    assert others == 48


async def test_an_hour_never_seen_on_that_kind_of_day_gets_no_forecast(
    session_factory: SessionFactory,
) -> None:
    await save_calendar(session_factory, datetime.date(2026, 11, 30), 9)
    await save(
        session_factory,
        StationHour,
        [
            station_hour(STATION, nine_oclock(4), pickups=3, returns=0, readings_full=40),
            # Seen, but on a Saturday.
            station_hour(STATION, nine_oclock(5) + HOUR, pickups=9, returns=9),
        ],
    )

    forecast = await run_baseline(session_factory)

    assert forecast == {(STATION, "pickups", nine_oclock(7)): 3.0}
