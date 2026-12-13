"""Migrations: `alembic upgrade head` builds every table, and the tables match the models."""

import datetime
import io
import os
import pathlib
import subprocess
import sys

import alembic.command
import psycopg.errors
import pytest
import sqlalchemy
import sqlalchemy.exc
import sqlalchemy.ext.asyncio

from tests.conftest import REPO_ROOT, alembic_config
from velib.models import StationHour

TABLES = {
    "stations",
    "station_status_15min",
    "weather_forecasts",
    "weather_model_runs",
    "fetch_log",
    "weather_actuals",
    "backfill_log",
    "flows_15min",
    "calendar_days",
    "station_facts",
    "station_neighbours",
    "station_hourly",
    "station_neighbours_hourly",
    "network_hourly",
}
VIEWS = {
    "calendar_hourly",
    "weather_actuals_hourly",
    "weather_forecasts_hourly",
    "station_weather_point",
    "station_hourly_model",
}
BEFORE_HOURLY = "37123373bd10"
BEFORE_CLOSED_HOURS = "acd15b51044b"
HOURLY = {"station_hourly", "station_neighbours_hourly", "network_hourly"}


def relations(database_url: str) -> tuple[set[str], set[str]]:
    """The names of the tables and of the views in the test database."""
    engine = sqlalchemy.create_engine(database_url)
    with engine.connect() as connection:
        inspector = sqlalchemy.inspect(connection)
        found = set(inspector.get_table_names()), set(inspector.get_view_names())
    engine.dispose()
    return found


async def test_upgrade_head_creates_every_table_and_the_ts_index(
    engine: sqlalchemy.ext.asyncio.AsyncEngine,
) -> None:
    async with engine.connect() as connection:
        tables, ts_indexes = await connection.run_sync(
            lambda sync: (
                set(sqlalchemy.inspect(sync).get_table_names()),
                [
                    index["column_names"]
                    for index in sqlalchemy.inspect(sync).get_indexes("station_status_15min")
                ],
            )
        )

    assert tables >= TABLES
    assert ["ts"] in ts_indexes


def test_upgrade_head_creates_every_view(database_url: str) -> None:
    assert relations(database_url)[1] == VIEWS


def test_the_hourly_revision_can_be_undone_and_applied_again(database_url: str) -> None:
    config = alembic_config(database_url)

    alembic.command.downgrade(config, BEFORE_HOURLY)
    try:
        tables, views = relations(database_url)
        assert tables >= TABLES - HOURLY
        assert not tables & HOURLY
        assert views == set()
    finally:
        alembic.command.upgrade(config, "head")

    tables, views = relations(database_url)
    assert tables >= TABLES
    assert views == VIEWS


def test_the_closed_hours_revision_can_be_undone_and_applied_again(database_url: str) -> None:
    config = alembic_config(database_url)
    engine = sqlalchemy.create_engine(database_url)
    model_view = sqlalchemy.table(
        "station_hourly_model", sqlalchemy.column("ts"), sqlalchemy.column("pickups_model")
    )
    hour = datetime.datetime(2026, 12, 12, 14, tzinfo=datetime.UTC)
    # A station closed at all four checks of an hour, with a bike there at every reading.
    closed_hour = {
        "station_id": 213688169,
        "ts": hour,
        "flow_marks": 4,
        "pickups": 18,
        "status_marks": 4,
        "readings_got": 60,
        "readings_empty": 0,
        "readings_full": 0,
        "marks_out_of_service": 4,
    }

    def pickups_shown() -> float | None:
        with engine.connect() as connection:
            return connection.scalar(
                sqlalchemy.select(model_view.c.pickups_model).where(model_view.c.ts == hour)
            )

    with engine.begin() as connection:
        connection.execute(sqlalchemy.delete(StationHour))
        connection.execute(sqlalchemy.insert(StationHour).values(closed_hour))
    try:
        assert pickups_shown() is None

        alembic.command.downgrade(config, BEFORE_CLOSED_HOURS)
        try:
            # The view before this revision: a bike was there all hour, so the count shows.
            assert pickups_shown() == 18.0
            assert relations(database_url)[1] == VIEWS
        finally:
            alembic.command.upgrade(config, "head")

        assert pickups_shown() is None
        assert relations(database_url)[1] == VIEWS
    finally:
        with engine.begin() as connection:
            connection.execute(sqlalchemy.delete(StationHour))
        engine.dispose()


@pytest.mark.parametrize("direction", ["upgrade", "downgrade"])
def test_the_closed_hours_revision_gives_up_when_a_reader_holds_the_view(
    database_url: str, direction: str
) -> None:
    config = alembic_config(database_url)
    model_view = sqlalchemy.table("station_hourly_model", sqlalchemy.column("ts"))
    # The server drops a reader that sits in its transaction for 15 seconds, so a
    # revision with no lock timeout gets through in the end and fails this test,
    # instead of hanging the suite.
    reader_engine = sqlalchemy.create_engine(
        database_url, connect_args={"options": "-c idle_in_transaction_session_timeout=15000"}
    )
    if direction == "upgrade":
        alembic.command.downgrade(config, BEFORE_CLOSED_HOURS)
        migrate, target = alembic.command.upgrade, "head"
    else:
        migrate, target = alembic.command.downgrade, BEFORE_CLOSED_HOURS
    reader = reader_engine.connect()
    try:
        # A read of the view keeps its lock on the view until the transaction ends.
        reader.execute(sqlalchemy.select(model_view.c.ts)).all()

        with pytest.raises(sqlalchemy.exc.OperationalError) as refused:
            migrate(config, target)
    finally:
        reader.invalidate()
        reader.close()
        reader_engine.dispose()
        alembic.command.upgrade(config, "head")

    assert isinstance(refused.value.orig, psycopg.errors.LockNotAvailable)


def test_tables_match_the_models(database_url: str) -> None:
    config = alembic_config(database_url)
    config.stdout = io.StringIO()

    # Raises alembic.util.exc.AutogenerateDiffsDetected if the models drifted.
    alembic.command.check(config)

    assert "No new upgrade operations detected" in config.stdout.getvalue()


def test_alembic_cli_needs_only_database_url(database_url: str, tmp_path: pathlib.Path) -> None:
    # CI runs `alembic upgrade head` and `alembic check` with DATABASE_URL as the only setting.
    environment = {"PATH": os.environ["PATH"], "DATABASE_URL": database_url}
    config_files = ["-c", str(REPO_ROOT / "alembic.ini"), "-c", str(REPO_ROOT / "pyproject.toml")]
    for command in (["upgrade", "head"], ["check"]):
        result = subprocess.run(
            [sys.executable, "-m", "alembic", *config_files, *command],
            cwd=tmp_path,
            env=environment,
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr
    assert "No new upgrade operations detected" in result.stdout + result.stderr
