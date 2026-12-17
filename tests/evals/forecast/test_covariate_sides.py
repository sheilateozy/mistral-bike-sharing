"""The no-covariates side: made only before the held-out week, with the groups asked, and paired.

Timestral never runs here: a fake forecast gives 3 bikes at every level and hour, and
nothing for pick-ups or returns.
"""

import dataclasses
import datetime
import decimal
import pathlib
import uuid
from collections.abc import Collection, Sequence
from typing import Any, cast

import numpy
import pytest

from tests.evals.forecast.test_accuracy import STATION, T, _build
from tests.support.agent_rows import HOUR, SessionFactory, forecast_run, save
from velib.agent import tables
from velib.evals.forecast import covariates, without_covariates
from velib.evals.forecast.accuracy import Miss
from velib.forecast.model import timestral
from velib.forecast.model.timestral_inputs import CovariateGroup


@pytest.fixture
def forecasts(monkeypatch: pytest.MonkeyPatch) -> list[frozenset[CovariateGroup]]:
    """Fake inputs and a fake Timestral; gives the covariate groups each forecast was made with."""
    asked: list[frozenset[CovariateGroup]] = []

    async def build_inputs(
        _session: Any, stations: Sequence[int], as_of: datetime.datetime, horizon_hours: int
    ) -> tuple[tuple[int, ...], datetime.datetime, int]:
        return tuple(stations), as_of, horizon_hours

    def forecast(
        _model: Any,
        built: tuple[tuple[int, ...], datetime.datetime, int],
        groups: Collection[CovariateGroup],
        *,
        levels: Sequence[float],
        targets: Sequence[timestral.Target],
    ) -> timestral.Forecast:
        asked.append(frozenset(groups))
        stations, as_of, hours = built
        values = numpy.zeros((len(stations), len(targets), hours, len(levels)))
        values[:, targets.index(timestral.Target.BIKES_AVAILABLE)] = 3.0
        return timestral.Forecast(
            as_of=as_of,
            station_ids=stations,
            target_hours=tuple(as_of + (n + 1) * HOUR for n in range(hours)),
            covariate_groups=frozenset(groups),
            values=values,
            targets=tuple(targets),
        )

    monkeypatch.setattr(without_covariates.timestral_inputs, "build_inputs", build_inputs)
    monkeypatch.setattr(without_covariates.timestral, "forecast", forecast)
    monkeypatch.setattr(without_covariates.timestral, "load_model", object)
    return asked


def test_only_clocks_before_the_held_out_week_are_made_with_the_groups_asked(
    forecasts: list[frozenset[CovariateGroup]],
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The held-out week starts at midnight in Paris on 12 Dec: 23:00 UTC on the 11th."""
    # Never connected to: the fake inputs read nothing.
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://nobody@localhost:1/none")
    asked = lambda last, *groups: without_covariates.main(
        ["--out", str(tmp_path), "--first", last, "--last", last, *groups]
    )
    assert asked("2026-12-11T23:00Z") == 2
    assert forecasts == []
    assert asked("2026-12-11T22:00Z", "--groups", "weather") == 0
    assert asked("2026-12-11T21:00Z") == 0
    # With no --groups, no covariates at all: that is the "without" side.
    assert forecasts == [{CovariateGroup.WEATHER}, frozenset()]
    clock = datetime.datetime(2026, 12, 11, 22, tzinfo=datetime.UTC)
    assert without_covariates.path_of(tmp_path, clock).exists()


async def _labelled_run(session_factory: SessionFactory, label: str, bikes: float) -> None:
    """A Timestral run at T saved under `label`: `bikes` at every level and step."""
    run = forecast_run(
        uuid.uuid4(), T, source=tables.Source.TIMESTRAL, run_kind=tables.RunKind.REPLAY, label=label
    )
    await save(session_factory, tables.ForecastRun, [run])
    rows = [
        {
            "forecast_run_id": run["forecast_run_id"], "source": run["source"], "as_of": T,
            "run_kind": run["run_kind"], "station_id": STATION, "target": target,
            "target_ts": T + step * HOUR, "hours_ahead": step, "level": level, "value": value,
        }
        for target, value in ((tables.Target.BIKES_AVAILABLE, bikes), (tables.Target.PICKUPS, 0.0),
                              (tables.Target.RETURNS, 0.0))
        for step in (1, 2, 3)
        for level in tables.KNOTS
    ]  # fmt: skip
    await save(session_factory, tables.Forecast, rows)


@pytest.mark.usefixtures("forecasts")
async def test_only_the_forecasts_saved_under_the_label_asked_are_paired(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    """The real count is 2 at every step. The run under "hourly" says 4 bikes (a miss of 2),
    one under another label 9, and the one with no label 4; the file says 3 (a miss of 1)."""
    await _build(session_factory)
    await _labelled_run(session_factory, "hourly", 4.0)
    await _labelled_run(session_factory, "another", 9.0)
    made = await without_covariates.make(
        session_factory,
        cast("timestral.QuantileModel", object()),  # the fake forecast never uses it
        [T],
        [STATION],
        frozenset(),
        tmp_path,
    )
    assert made == 1

    pairs = await covariates.read_pairs(
        session_factory, saved="hourly", folder=tmp_path, clocks=[T], stations=[STATION]
    )
    bikes = sorted(
        (with_.step, with_.timestral, without.timestral)
        for with_, without in pairs
        if with_.series == "bikes"
    )
    assert bikes == [(1, 2, 1), (2, 2, 1), (3, 2, 1)]


def _case(real: int, levels: dict[decimal.Decimal, float], station: int = STATION) -> Miss:
    """A bike-count case of `real` bikes at `station`, forecast as `levels`."""
    return Miss(T.date(), 9, 1, "bikes", False, 0.0, 0.0, station, T, real, levels)


def test_each_range_counts_the_real_numbers_between_its_own_two_levels() -> None:
    """Each level forecasts 100 times itself: the 90% range is 5 to 95, the 50% one 25 to
    75, the 10% one 45 to 55. Each end has a real number on it and one just outside."""
    levels = {level: float(level) * 100 for level in tables.KNOTS}
    reals = (4, 5, 24, 25, 44, 45, 55, 56, 75, 76, 95, 96)
    misses = [_case(real, levels, station) for station, real in enumerate(reals)]
    side = covariates.compare(covariates.paired(misses, misses))["bikes"]["with"]
    assert side["inside"] == {"90%": 10 / 12, "50%": 6 / 12, "10%": 2 / 12}
    assert side["width_90"] == 90


def test_a_case_only_the_side_without_covariates_has_is_refused() -> None:
    both = _case(3, dict.fromkeys(tables.KNOTS, 3.0))
    an_hour_later = dataclasses.replace(both, clock=T + HOUR)
    with pytest.raises(ValueError, match="same cases"):
        covariates.paired([both], [both, an_hour_later])
