"""The covariates' worth: the same forecasts made without them, scored on the same cases."""

import datetime
import pathlib

import numpy
import pytest

from tests.evals.forecast.test_accuracy import OTHER, STATION, T, _levels
from velib.agent import tables
from velib.evals.forecast import covariates, without_covariates
from velib.evals.forecast.accuracy import Miss
from velib.forecast.jobs import backfill
from velib.forecast.model import forecaster


def _miss(
    miss: float, *, real: int = 5, day: int = 2, station: int = STATION, wide: float = 4
) -> Miss:
    """A bike-count case whose 90% range is `real` plus `miss`, give or take half of `wide`."""
    middle = real + miss
    levels = _levels(middle - wide / 2, middle + wide / 2, 0.5)
    clock = T.replace(day=day)
    return Miss(clock.date(), 9, 1, "bikes", False, miss, 0.0, station, clock, real, levels)


def test_each_sides_miss_coverage_and_width() -> None:
    pairs = covariates.paired(
        [_miss(1), _miss(1, station=OTHER)],
        [_miss(1, station=OTHER, wide=6), _miss(3)],
    )
    bikes = covariates.compare(pairs)["bikes"]
    assert (bikes["cases"], bikes["days"], bikes["days_better_with"]) == (2, 1, 1)
    assert bikes["with"] == {
        "average_miss": 1, "inside": {"90%": 1, "50%": 1, "10%": 1}, "width_90": 4,
    }  # fmt: skip
    # Without: one range from 6 to 10 misses the real 5; the other, 3 to 9, holds it.
    assert bikes["without"]["average_miss"] == 2
    assert bikes["without"]["inside"]["90%"] == 0.5
    assert bikes["without"]["width_90"] == 5
    assert bikes["extra_miss_without"] == 1


def test_sides_with_different_cases_are_refused() -> None:
    with pytest.raises(ValueError, match="same cases"):
        covariates.paired([_miss(1)], [_miss(1, station=OTHER)])


def test_a_saved_file_reads_back_as_the_saved_forecasts_do(tmp_path: pathlib.Path) -> None:
    """Three hours are kept of those asked, and every level comes back under its own key."""
    hours = 5
    values = numpy.arange(3 * hours * len(backfill.KNOTS), dtype=float).reshape(1, 3, hours, -1)
    made = forecaster.Forecast(
        as_of=T,
        station_ids=(STATION,),
        target_hours=tuple(T + datetime.timedelta(hours=n + 1) for n in range(hours)),
        covariate_groups=frozenset(),
        values=values,
    )
    path = without_covariates.path_of(tmp_path, T)
    without_covariates._save(
        backfill.forecast_table(backfill.first_steps(made), backfill.KNOTS), path
    )
    found = covariates.file_levels(path)
    assert set(found[STATION]) == set(tables.Target)
    for number, target in enumerate(forecaster.Target):
        steps = found[STATION][target]
        assert len(steps) == 3
        assert list(steps[2]) == list(tables.KNOTS)
        assert steps[2][tables.KNOTS[4]] == values[0, number, 2, 4]


def test_the_held_out_week_is_refused(capsys: pytest.CaptureFixture[str]) -> None:
    code = without_covariates.main(
        ["--out", "x", "--first", "2026-12-11T00:00Z", "--last", "2026-12-12T00:00Z"]
    )
    assert code == 2
    assert "held_out" in capsys.readouterr().out
