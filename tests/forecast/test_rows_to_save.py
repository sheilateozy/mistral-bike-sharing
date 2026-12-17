"""A forecast's numbers become `forecasts` rows: each with its station, target, hour, step and level."""

import datetime
import decimal
import uuid

import numpy as np
import pytest

from velib.agent import tables
from velib.forecast.model import timestral
from velib.forecast.saving import rows_to_save

AS_OF = datetime.datetime(2026, 12, 12, 14, tzinfo=datetime.UTC)
HOURS = tuple(AS_OF + datetime.timedelta(hours=step) for step in (1, 2, 3))
STATIONS = (1001, 2002)
LEVELS = (decimal.Decimal("0.05"), tables.MIDDLE, decimal.Decimal("0.95"))


def test_every_number_is_one_row_named_by_where_it_sits_in_the_forecast() -> None:
    # 1000 x station + 100 x target + 10 x hour + level's place: each value says where it sat.
    values = np.fromfunction(
        lambda station, target, hour, level: 1000 * station + 100 * target + 10 * hour + level,
        (len(STATIONS), len(timestral.Target), len(HOURS), len(LEVELS)),
    )
    result = timestral.Forecast(AS_OF, STATIONS, HOURS, frozenset(), values)
    run_id = uuid.uuid4()

    rows = rows_to_save.forecast_rows(run_id, result, tables.RunKind.LIVE, levels=LEVELS)

    assert len(rows) == values.size
    assert {
        (row["forecast_run_id"], row["source"], row["as_of"], row["run_kind"]) for row in rows
    } == {(run_id, "timestral", AS_OF, "live")}
    by_key = {(r["station_id"], r["target"], r["target_ts"], r["level"]): r for r in rows}
    last = by_key[2002, "bikes_available", HOURS[2], decimal.Decimal("0.95")]
    assert (last["hours_ahead"], last["value"]) == (3, pytest.approx(1222.0))
    first = by_key[1001, "pickups", HOURS[0], decimal.Decimal("0.05")]
    assert (first["hours_ahead"], first["value"]) == (1, pytest.approx(0.0))
