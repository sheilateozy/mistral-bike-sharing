"""The backfill's command line: a step run the way it is run by hand."""

import datetime
import pathlib
import sys

import pytest
import sqlalchemy

from tests.support.archive_files import Station, write_hugging_face
from velib.backfill import __main__ as backfill_main
from velib.shared.database_tables import BackfillLog, StationStatus

UTC = datetime.UTC


def test_the_stations_step_loads_the_days_it_is_given_into_the_database_in_database_url(
    database_url: str, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = sqlalchemy.create_engine(database_url)
    with engine.begin() as connection:
        connection.execute(sqlalchemy.delete(StationStatus))
        connection.execute(sqlalchemy.delete(BackfillLog))
    snapshots = [
        (
            datetime.datetime(2026, 11, day, 13, 58, tzinfo=UTC),
            [
                Station(
                    213688169,
                    mechanical=day,
                    ebikes=0,
                    docks=20,
                    last_reported=datetime.datetime(2026, 11, day, 13, 55, tzinfo=UTC),
                )
            ],
        )
        for day in (10, 11, 12, 13, 14, 15)
    ]
    write_hugging_face(tmp_path, snapshots)
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "velib.backfill",
            "stations",
            f"--archives={tmp_path}",
            "--first=2026-11-10",
            "--last=2026-11-15",
            "--before=2026-11-15T14:00Z",
            "--workers=2",
            "--pause-seconds=0",
        ],
    )

    backfill_main.main()

    with engine.connect() as connection:
        loaded = connection.execute(
            sqlalchemy.select(StationStatus.ts, StationStatus.bikes).order_by(StationStatus.ts)
        ).all()
    engine.dispose()
    # Every day but the last, whose 14:00 mark is the cut-off.
    assert loaded == [
        (datetime.datetime(2026, 11, day, 14, 0, tzinfo=UTC), day) for day in (10, 11, 12, 13, 14)
    ]
