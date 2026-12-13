"""The forecaster: what it hands Timestral, and what it keeps of the answer."""

import dataclasses
import datetime
import os
import threading
from collections.abc import Sequence

import numpy
import pytest

from velib.agent.timestral import forecaster
from velib.agent.timestral.inputs import GROUP_ROWS, CovariateGroup, FloatArray, ForecastInputs

UTC = datetime.UTC
HOUR = datetime.timedelta(hours=1)
# Timestral's own 21 levels.
MODEL_LEVELS = (0.01, 0.05, *(round(0.1 + 0.05 * step, 2) for step in range(17)), 0.95, 0.99)
HISTORY = 40


def make_inputs(stations: int = 2, history: int = HISTORY) -> ForecastInputs:
    """Inputs with a different number in every cell, so a swapped row or axis shows."""
    last_hour = datetime.datetime(2026, 12, 12, 0, tzinfo=UTC)
    rng = numpy.random.default_rng(7)

    def rows(length: int) -> FloatArray:
        return rng.uniform(1.0, 9.0, size=(stations, length))

    pickups = rows(history)
    pickups[0, 5] = numpy.nan  # a hidden hour
    return ForecastInputs(
        as_of=last_hour + HOUR / 2,
        station_ids=tuple(1001 + station for station in range(stations)),
        hours=tuple(last_hour - HOUR * back for back in reversed(range(history))),
        target_hours=tuple(last_hour + HOUR * ahead for ahead in range(1, 25)),
        pickups=pickups,
        returns=rows(history),
        bikes=rows(history),
        known={
            name: rows(history + 24)
            for group in (CovariateGroup.CALENDAR, CovariateGroup.WEATHER, CovariateGroup.CLOSURES)
            for name in GROUP_ROWS[group]
        },
        past={name: rows(history) for name in GROUP_ROWS[CovariateGroup.PAST_SERIES]},
    )


@dataclasses.dataclass(frozen=True)
class Call:
    """What one `forecast` call on the fake model was given."""

    context: FloatArray
    prediction_length: int
    past_covariates: FloatArray | None
    known_covariates: FloatArray | None
    symmetric_averaging: bool
    clip_nonnegative: bool


@dataclasses.dataclass(frozen=True)
class FakeAnswer:
    """Shaped like Timestral's own `Forecast`."""

    quantiles: FloatArray
    quantile_levels: Sequence[float]


class FakeModel:
    """Stands in for Timestral: records each call and answers with numbers that say where they sit.

    The value for series `s`, variate `v`, step `h` at level `p` is
    `1000 * s + 100 * v + h + p - shift`, so each cell is different and, with a
    `shift`, the low levels of the first hours fall below zero.
    """

    def __init__(self, levels: Sequence[float] = MODEL_LEVELS, shift: float = 0.0) -> None:
        self.calls: list[Call] = []
        self.threads: list[int] = []  # the thread each call ran on
        self.levels = levels
        self.shift = shift

    def forecast(
        self,
        context: FloatArray,
        prediction_length: int,
        *,
        past_covariates: FloatArray | None,
        known_covariates: FloatArray | None,
        symmetric_averaging: bool,
        clip_nonnegative: bool,
    ) -> FakeAnswer:
        """Record the call; answer in Timestral's shape (series, variates, steps, levels)."""
        self.threads.append(threading.get_ident())
        self.calls.append(
            Call(
                context,
                prediction_length,
                past_covariates,
                known_covariates,
                symmetric_averaging,
                clip_nonnegative,
            )
        )
        series, variates, _ = context.shape
        s, v, h, p = numpy.meshgrid(
            numpy.arange(series),
            numpy.arange(variates),
            numpy.arange(prediction_length),
            numpy.array(self.levels),
            indexing="ij",
        )
        return FakeAnswer(1000.0 * s + 100.0 * v + h + p - self.shift, self.levels)


def test_the_demand_call_forecasts_pickups_and_returns_together_with_every_covariate() -> None:
    inputs = make_inputs()
    model = FakeModel()

    forecaster.forecast(model, inputs, forecaster.ALL_GROUPS)

    demand = model.calls[0]
    assert demand.prediction_length == 24
    assert demand.context.shape == (2, 2, HISTORY)
    numpy.testing.assert_array_equal(demand.context[:, 0], inputs.pickups)
    numpy.testing.assert_array_equal(demand.context[:, 1], inputs.returns)
    assert numpy.isnan(demand.context[0, 0, 5])  # the hidden hour stays missing
    known_names = (
        "is_weekend",
        "is_public_holiday",
        "is_school_holiday",
        "precipitation_mm",
        "temperature_c",
        "wind_speed_kmh",
        "station_shut",
        "neighbours_shut",
    )
    assert demand.known_covariates is not None
    assert demand.known_covariates.shape == (2, 8, HISTORY + 24)
    for row, name in enumerate(known_names):
        numpy.testing.assert_array_equal(demand.known_covariates[:, row], inputs.known[name])
    assert demand.past_covariates is not None
    assert demand.past_covariates.shape == (2, 4, HISTORY)
    numpy.testing.assert_array_equal(demand.past_covariates[:, 0], inputs.bikes)
    for row, name in enumerate(
        ("network_pickups", "neighbour_minutes_empty", "neighbour_minutes_full"), start=1
    ):
        numpy.testing.assert_array_equal(demand.past_covariates[:, row], inputs.past[name])


def test_a_forecast_is_given_the_known_covariates_only_unless_told_otherwise() -> None:
    model = FakeModel()

    result = forecaster.forecast(model, make_inputs())

    demand, availability = model.calls
    assert demand.known_covariates is not None
    assert demand.known_covariates.shape[1] == 8
    assert availability.known_covariates is not None
    assert demand.past_covariates is None
    assert availability.past_covariates is None
    assert result.covariate_groups == frozenset(
        {CovariateGroup.CALENDAR, CovariateGroup.WEATHER, CovariateGroup.CLOSURES}
    )


def test_the_availability_call_forecasts_bikes_on_their_own() -> None:
    inputs = make_inputs()
    model = FakeModel()

    forecaster.forecast(model, inputs, forecaster.ALL_GROUPS)

    assert len(model.calls) == 2
    availability = model.calls[1]
    assert availability.prediction_length == 24
    assert availability.context.shape == (2, 1, HISTORY)
    numpy.testing.assert_array_equal(availability.context[:, 0], inputs.bikes)
    assert availability.known_covariates is not None
    numpy.testing.assert_array_equal(availability.known_covariates, model.calls[0].known_covariates)
    # Bikes are the target here, so they are not also a covariate.
    assert availability.past_covariates is not None
    assert availability.past_covariates.shape == (2, 3, HISTORY)
    numpy.testing.assert_array_equal(
        availability.past_covariates[:, 0], inputs.past["network_pickups"]
    )


def test_both_calls_switch_averaging_off_and_ask_for_no_negative_forecasts() -> None:
    model = FakeModel()

    forecaster.forecast(model, make_inputs())

    assert [call.symmetric_averaging for call in model.calls] == [False, False]
    assert [call.clip_nonnegative for call in model.calls] == [True, True]


def test_the_result_keeps_five_levels_for_three_targets_per_station_and_hour() -> None:
    inputs = make_inputs()

    result = forecaster.forecast(FakeModel(), inputs, forecaster.ALL_GROUPS)

    assert result.as_of == inputs.as_of
    assert result.station_ids == inputs.station_ids
    assert result.target_hours == inputs.target_hours
    assert result.covariate_groups == frozenset(CovariateGroup)
    assert result.values.shape == (2, 3, 24, 5)
    assert list(forecaster.Target) == ["pickups", "returns", "bikes_available"]
    assert forecaster.LEVELS == (0.10, 0.25, 0.50, 0.75, 0.90)
    # Station 2, 7 hours ahead: pick-ups and returns come from the demand call's two
    # variates, bikes from the availability call's only one.
    station, hour = 1, 6
    assert result.values[station, 0, hour].tolist() == pytest.approx(
        [1006.1, 1006.25, 1006.5, 1006.75, 1006.9]
    )
    assert result.values[station, 1, hour].tolist() == pytest.approx(
        [1106.1, 1106.25, 1106.5, 1106.75, 1106.9]
    )
    assert result.values[station, 2, hour].tolist() == pytest.approx(
        [1006.1, 1006.25, 1006.5, 1006.75, 1006.9]
    )
    assert result.values[0, 0, 0].tolist() == pytest.approx([0.1, 0.25, 0.5, 0.75, 0.9])


def test_levels_are_found_by_value_wherever_the_model_puts_them() -> None:
    reordered = (0.5, 0.9, 0.1, 0.75, 0.25, 0.01)

    result = forecaster.forecast(FakeModel(levels=reordered), make_inputs())

    assert result.values[0, 0, 3].tolist() == pytest.approx([3.1, 3.25, 3.5, 3.75, 3.9])


def test_a_model_without_one_of_the_five_levels_is_refused() -> None:
    with pytest.raises(ValueError, match=r"0\.25"):
        forecaster.forecast(FakeModel(levels=(0.1, 0.5, 0.75, 0.9)), make_inputs())


def test_a_forecast_below_zero_is_raised_to_zero() -> None:
    result = forecaster.forecast(FakeModel(shift=0.6), make_inputs())

    # First hour of the first station: the model said -0.5, -0.35, -0.1, 0.15 and 0.3.
    assert result.values[0, 0, 0].tolist() == pytest.approx([0.0, 0.0, 0.0, 0.15, 0.3])
    assert result.values[0, 2, 0].tolist() == pytest.approx([0.0, 0.0, 0.0, 0.15, 0.3])
    assert (result.values >= 0).all()
    assert result.values[1, 1, 6].tolist() == pytest.approx(
        [1105.5, 1105.65, 1105.9, 1106.15, 1106.3]
    )


@pytest.mark.parametrize(
    ("groups", "known_rows", "demand_past_rows", "availability_past_rows"),
    [
        ({CovariateGroup.CALENDAR}, 3, None, None),
        ({CovariateGroup.WEATHER, CovariateGroup.CLOSURES}, 5, None, None),
        ({CovariateGroup.PAST_SERIES}, None, 4, 3),
        (set(), None, None, None),
    ],
)
def test_a_group_that_is_switched_off_is_not_given_to_the_model(
    groups: set[CovariateGroup],
    known_rows: int | None,
    demand_past_rows: int | None,
    availability_past_rows: int | None,
) -> None:
    model = FakeModel()

    result = forecaster.forecast(model, make_inputs(), groups)

    def row_count(rows: FloatArray | None) -> int | None:
        return None if rows is None else rows.shape[1]

    demand, availability = model.calls
    assert row_count(demand.known_covariates) == known_rows
    assert row_count(availability.known_covariates) == known_rows
    assert row_count(demand.past_covariates) == demand_past_rows
    assert row_count(availability.past_covariates) == availability_past_rows
    assert result.covariate_groups == frozenset(groups)


def test_weather_alone_is_the_three_weather_rows() -> None:
    inputs = make_inputs()
    model = FakeModel()

    forecaster.forecast(model, inputs, {CovariateGroup.WEATHER})

    known = model.calls[0].known_covariates
    assert known is not None
    for row, name in enumerate(("precipitation_mm", "temperature_c", "wind_speed_kmh")):
        numpy.testing.assert_array_equal(known[:, row], inputs.known[name])


@pytest.mark.skipif(
    os.environ.get("VELIB_TIMESTRAL_WEIGHTS") != "1",
    reason="loads Timestral's real weights (837 MB): set VELIB_TIMESTRAL_WEIGHTS=1 to run",
)
def test_the_real_model_forecasts_a_daily_rhythm_through_gaps() -> None:
    inputs = make_inputs(history=14 * 24)
    hours_of_day = numpy.array([hour.hour for hour in inputs.hours])
    busy_by_day = 6.0 + 5.0 * numpy.sin(2 * numpy.pi * hours_of_day / 24)
    rhythm = dataclasses.replace(
        inputs,
        pickups=numpy.where(numpy.isnan(inputs.pickups), numpy.nan, busy_by_day),
        returns=numpy.tile(busy_by_day, (2, 1)),
    )

    result = forecaster.forecast(forecaster.load_model(), rhythm)

    assert result.values.shape == (2, 3, 24, 5)
    assert numpy.isfinite(result.values).all()
    assert (result.values >= 0).all()
    assert (numpy.diff(result.values, axis=-1) >= 0).all()  # levels in order
    # The middle forecast of pick-ups follows the rhythm: busier at its peak than its trough.
    target_hours_of_day = numpy.array([hour.hour for hour in result.target_hours])
    middle = result.values[0, 0, :, 2]
    assert middle[target_hours_of_day == 6][0] > middle[target_hours_of_day == 18][0] + 3
