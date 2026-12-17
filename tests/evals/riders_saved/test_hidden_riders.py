"""The hidden-rider estimator checked against hours in which every rider was seen."""

import csv
import datetime
import pathlib

import pytest

from tests.support.agent_rows import SessionFactory, save, save_calendar, station_hour, utc
from velib.evals.riders_saved.hidden_riders import check_estimator
from velib.shared.database_tables import StationHour

STATION = 31


async def test_hidden_hours_are_estimated_from_days_before_and_compared_with_the_count(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    """Hour 08:00-09:00 UTC (09:00 Paris) on Mon 30 Nov and Tue 1 Dec had 6 pick-ups, all
    seen. On Wed 2 Dec it had 9: the estimate from the days before is 6, so the error is -3.
    The same hour on Thu 3 Dec was empty 10 minutes, so it is not a test case. Returns are 0
    throughout, estimated 0."""
    await save_calendar(session_factory, datetime.date(2026, 11, 28), 10)
    await save(
        session_factory,
        StationHour,
        [
            station_hour(STATION, utc(11, 30, 9), pickups=6),
            station_hour(STATION, utc(12, 1, 9), pickups=6),
            station_hour(STATION, utc(12, 2, 9), pickups=9),
            station_hour(STATION, utc(12, 3, 9), pickups=4, readings_empty=10),
        ],
    )
    rows = await check_estimator(
        session_factory,
        stations=[STATION],
        first_day=datetime.date(2026, 12, 2),
        last_day=datetime.date(2026, 12, 3),
        out_dir=tmp_path,
    )
    served = [row for row in rows if row["fill"] == "served_rate" and row["side"] == "pickups"]
    assert [(row["hour_end"], row["real"], row["estimate"]) for row in served] == [
        ("2026-12-02T09:00:00+00:00", 9, pytest.approx(6.0))
    ]
    assert served[0]["day_or_night"] == "day"
    with (tmp_path / "estimator_summary.csv").open() as file:
        summary = {(row["fill"], row["side"], row["group"]): row for row in csv.DictReader(file)}
    assert float(summary["served_rate", "pickups", "all"]["bias"]) == pytest.approx(-3.0)
    assert float(summary["served_rate", "pickups", "all"]["relative_bias"]) == pytest.approx(
        -1 / 3, abs=1e-4
    )
    assert summary["served_rate", "pickups", f"station {STATION}"]["hours"] == "1"
    assert (tmp_path / "estimator.md").read_text().startswith("# Hidden-rider estimator check")


async def test_refuses_the_held_out_week(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    with pytest.raises(ValueError, match="held out"):
        await check_estimator(
            session_factory,
            stations=[STATION],
            first_day=datetime.date(2026, 12, 10),
            last_day=datetime.date(2026, 12, 12),
            out_dir=tmp_path,
        )
