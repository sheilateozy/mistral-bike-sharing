"""Saving a night's forecast: the run row, and each number with its hour, step and level."""

import datetime
import decimal

import pytest
import sqlalchemy

from tests.test_hourly_views import SessionFactory
from tests.test_timestral_forecaster import FakeModel
from tests.test_timestral_inputs import AS_OF, BASTILLE, ODEON, TARGETS, seed
from velib.agent import tables
from velib.agent.timestral import store

SATURDAY = datetime.date(2026, 12, 12)


async def test_a_nights_forecast_is_saved_as_one_run_and_its_numbers(
    session_factory: SessionFactory,
) -> None:
    await seed(session_factory)

    run_id = await store.forecast_and_save_night(
        session_factory, FakeModel(), (ODEON, BASTILLE), SATURDAY, tables.RunKind.REPLAY, "rung-3"
    )

    async with session_factory() as session:
        run = (await session.execute(sqlalchemy.select(tables.ForecastRun))).scalars().one()
        rows = (await session.execute(sqlalchemy.select(tables.Forecast))).scalars().all()
    assert (run.forecast_run_id, run.source, run.model) == (run_id, "timestral", "Timestral-209M")
    assert (run.as_of, run.run_kind, run.label, run.status) == (AS_OF, "replay", "rung-3", "ok")
    assert run.finished_at is not None
    assert run.finished_at >= run.started_at
    assert run.settings["levels"] == ["0.10", "0.25", "0.50", "0.75", "0.90"]
    assert len(rows) == 2 * 3 * 24 * 5
    assert {(row.forecast_run_id, row.source, row.as_of, row.run_kind) for row in rows} == {
        (run_id, "timestral", AS_OF, "replay")
    }
    # The fake model answers 1000 x station + 100 x variate + hour + level, so each
    # saved number says which station, target, hour and level it was read from.
    by_key = {(r.station_id, r.target, r.target_ts, r.level): r for r in rows}
    first = by_key[ODEON, "pickups", TARGETS[0], decimal.Decimal("0.10")]
    assert (first.hours_ahead, first.value) == (1, pytest.approx(0.1))
    last = by_key[BASTILLE, "returns", TARGETS[23], decimal.Decimal("0.90")]
    assert (last.hours_ahead, last.value) == (24, pytest.approx(1123.9))
    middle = by_key[BASTILLE, "bikes_available", TARGETS[6], tables.MIDDLE]
    assert (middle.hours_ahead, middle.value) == (7, pytest.approx(1006.5))
    assert {row.hours_ahead for row in rows if row.target_ts == TARGETS[11]} == {12}


async def test_a_forecast_that_fails_leaves_a_failed_run_and_no_numbers(
    session_factory: SessionFactory,
) -> None:
    await seed(session_factory)

    lacks_levels = FakeModel(levels=(0.5,))  # the forecaster refuses a model like this

    with pytest.raises(ValueError, match="levels"):
        await store.forecast_and_save_night(
            session_factory, lacks_levels, (ODEON, BASTILLE), SATURDAY, tables.RunKind.LIVE
        )

    async with session_factory() as session:
        run = (await session.execute(sqlalchemy.select(tables.ForecastRun))).scalars().one()
        numbers = (await session.execute(sqlalchemy.select(tables.Forecast))).scalars().all()
    assert (run.status, run.run_kind, run.label, run.as_of) == ("failed", "live", None, AS_OF)
    assert numbers == []
