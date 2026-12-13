"""Forecasting a plan night: the clock it uses, and that a replay sees what the night saw."""

import datetime
import threading

import numpy
import pytest

from tests.test_hourly_views import SessionFactory, save, station_hour
from tests.test_timestral_forecaster import FakeModel
from tests.test_timestral_inputs import AS_OF, BASTILLE, HISTORY, ODEON, TARGETS, seed
from velib.agent.timestral import replay
from velib.models import StationHour

UTC = datetime.UTC
SATURDAY = datetime.date(2026, 12, 12)


@pytest.mark.parametrize(
    ("plan_date", "clock"),
    [
        # Winter: Paris is one hour ahead of UTC.
        (SATURDAY, datetime.datetime(2026, 12, 12, 0, 30, tzinfo=UTC)),
        # Summer: two hours ahead, so 01:30 in Paris is still the day before in UTC.
        (datetime.date(2027, 7, 1), datetime.datetime(2027, 6, 30, 23, 30, tzinfo=UTC)),
    ],
)
def test_the_plan_is_made_at_half_past_one_in_paris(
    plan_date: datetime.date, clock: datetime.datetime
) -> None:
    assert replay.plan_run_clock(plan_date) == clock
    assert replay.plan_run_clock(plan_date).utcoffset() == datetime.timedelta(0)


async def test_a_nights_forecast_is_made_from_what_was_known_at_half_past_one(
    session_factory: SessionFactory,
) -> None:
    await seed(session_factory)
    model = FakeModel()

    result = await replay.forecast_night(session_factory, model, (ODEON, BASTILLE), SATURDAY)

    assert result.as_of == AS_OF
    assert result.station_ids == (ODEON, BASTILLE)
    assert result.target_hours == TARGETS
    assert result.values.shape == (2, 3, 24, 5)
    demand = model.calls[0]
    assert demand.context.shape == (2, 2, len(HISTORY))
    assert demand.context[0, 0].tolist() == [18.0] * len(HISTORY)  # Odéon's pick-ups


async def test_a_replay_of_a_past_night_does_not_see_the_days_after_it(
    session_factory: SessionFactory,
) -> None:
    await seed(session_factory)
    on_the_night = FakeModel()
    await replay.forecast_night(session_factory, on_the_night, (ODEON, BASTILLE), SATURDAY)

    # The day goes by: its hours are now in the tables.
    await save(
        session_factory,
        StationHour,
        [station_hour(ODEON, hour, pickups=40) for hour in TARGETS],
    )
    later = FakeModel()
    await replay.forecast_night(session_factory, later, (ODEON, BASTILLE), SATURDAY)

    for seen_then, seen_later in zip(on_the_night.calls, later.calls, strict=True):
        numpy.testing.assert_array_equal(seen_later.context, seen_then.context)
        assert seen_later.known_covariates is not None
        numpy.testing.assert_array_equal(seen_later.known_covariates, seen_then.known_covariates)


async def test_the_model_runs_off_the_event_loop(session_factory: SessionFactory) -> None:
    await seed(session_factory)
    model = FakeModel()

    await replay.forecast_night(session_factory, model, (ODEON,), SATURDAY)

    assert len(model.threads) == 2
    assert threading.get_ident() not in model.threads
