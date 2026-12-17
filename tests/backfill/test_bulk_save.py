"""The bulk path: rows travel as a file that the database imports, then one statement merges them."""

import datetime
import json
import pathlib
from typing import Any

import pytest
import sqlalchemy

from tests.backfill.test_stations import GODARD, LATER, NATION, log_rows, nov, station, table
from tests.backfill.test_weather import FakePastWeather as weather_fake
from tests.support.archive_files import Snapshot, write_hugging_face
from tests.support.bulk import FileImporter, SessionFactory
from velib.backfill.loading import bulk_save, cloud_sql
from velib.backfill.tables import flows as backfill_flows
from velib.backfill.tables import stations
from velib.backfill.tables import weather as backfill_weather
from velib.shared import database
from velib.shared.database_tables import Flow, StationStatus, WeatherForecast

DAY = datetime.date(2026, 11, 10)
RUN = datetime.datetime(2026, 11, 10, 3, 0, tzinfo=datetime.UTC)


def snapshots() -> list[Snapshot]:
    """Two marks: full rows, a station that isn't renting, and a snapshot too old for counts."""
    return [
        (nov(10, 12, 14), [station(GODARD, nov(10, 12, 14), mechanical=3, ebikes=2, docks=0)]),
        (
            nov(10, 12, 15),
            [
                station(GODARD, nov(10, 12, 15), mechanical=0, ebikes=0, docks=25),
                station(NATION, nov(10, 12, 15), mechanical=7, ebikes=1, renting=False),
            ],
        ),
        (nov(10, 12, 21), [station(GODARD, nov(10, 12, 21), mechanical=4, ebikes=4)]),
    ]


async def stage_tables(session_factory: SessionFactory) -> list[str]:
    """The names of the staging tables that exist."""
    async with session_factory() as session:
        connection = await session.connection()
        names = await connection.run_sync(lambda sync: sqlalchemy.inspect(sync).get_table_names())
    return [name for name in names if name.startswith(bulk_save.STAGE_PREFIX)]


async def backfill(
    root: pathlib.Path, session_factory: SessionFactory, importer: FileImporter, **options: Any
) -> int:
    """Backfill 10 November through the bulk path."""
    bulk = bulk_save.Bulk(importer, root / "stage", session_factory)
    return await stations.backfill_stations(
        root, DAY, DAY, before=LATER, session_factory=session_factory, bulk=bulk, **options
    )


async def test_rows_sent_as_a_file_arrive_equal_to_the_rows_that_were_built(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    write_hugging_face(tmp_path, snapshots())
    built = [row for batch in stations.build_day(tmp_path, DAY, LATER) for row in batch.rows]
    importer = FileImporter(session_factory)

    added = await backfill(tmp_path, session_factory, importer)

    assert added == len(built) == 3
    # Blank counts, false flags and times all survive the trip through the file.
    assert any(row["bikes"] is None for row in built)
    assert await table(session_factory) == {(row["station_id"], row["ts"]): row for row in built}
    assert importer.files == [("backfill_stage_station_status_15min", 3)]
    (logged,) = await log_rows(session_factory)
    assert (logged.batch, logged.rows_built, logged.rows_inserted) == ("2026-11-10", 3, 3)
    # Nothing is left behind: no staging table, no local file.
    assert await stage_tables(session_factory) == []
    assert list((tmp_path / "stage").iterdir()) == []


async def test_the_bulk_path_never_changes_a_row_already_there_and_a_second_run_adds_nothing(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    write_hugging_face(tmp_path, snapshots())
    built = [row for batch in stations.build_day(tmp_path, DAY, LATER) for row in batch.rows]
    # One of the three rows is already in the table with other counts, as if the
    # collector (or the earlier row-by-row load) had written it.
    live: dict[str, Any] = {**built[0], "bikes": 99, "readings_got": 14}
    async with session_factory() as session, session.begin():
        await database.upsert(session, StationStatus, [live])

    first = await backfill(tmp_path, session_factory, FileImporter(session_factory))
    second = await backfill(tmp_path, session_factory, FileImporter(session_factory), again=True)

    assert (first, second) == (2, 0)
    rows = await table(session_factory)
    assert len(rows) == 3
    assert rows[live["station_id"], live["ts"]] == live
    assert [entry.rows_inserted for entry in await log_rows(session_factory)] == [2, 0]


async def test_an_import_that_lost_rows_stops_the_load_and_adds_nothing(
    session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    write_hugging_face(tmp_path, snapshots())

    with pytest.raises(bulk_save.StagedRowsError):
        await backfill(tmp_path, session_factory, FileImporter(session_factory, keep=2))

    assert await table(session_factory) == {}
    assert await log_rows(session_factory) == []
    # The staged rows stay for a look after a failure; the next try replaces them.
    assert await stage_tables(session_factory) == ["backfill_stage_station_status_15min"]
    await bulk_save.drop_stages(session_factory, [StationStatus])


class FakeResponse:
    """One answer of the Cloud SQL Admin API."""

    def __init__(self, body: dict[str, Any], status: int = 200) -> None:
        self.body = body
        self.status_code = status
        self.text = json.dumps(body)

    def json(self) -> dict[str, Any]:
        """The answer's JSON body."""
        return self.body


class FakeAdminApi:
    """The Admin API's two calls: start an import, then ask how the operation is doing."""

    def __init__(self, answers: list[FakeResponse]) -> None:
        self.answers = answers
        self.calls: list[tuple[str, str, dict[str, Any] | None]] = []

    def request(self, method: str, url: str, **options: Any) -> FakeResponse:
        """Record the call and give the next prepared answer."""
        self.calls.append((method, url, options.get("json")))
        return self.answers.pop(0)


class FakeBucket:
    """A bucket that remembers which files were uploaded and deleted."""

    def __init__(self) -> None:
        self.uploaded: list[str] = []
        self.deleted: list[str] = []

    def upload(self, file: pathlib.Path, name: str) -> None:
        """Remember an upload."""
        assert file.exists()
        self.uploaded.append(name)

    def delete(self, name: str) -> None:
        """Remember a delete."""
        self.deleted.append(name)


def importer(api: FakeAdminApi, bucket: FakeBucket) -> cloud_sql.CloudSqlImporter:
    """An importer for a made-up instance, wired to the fakes, that never waits."""
    return cloud_sql.CloudSqlImporter(
        cloud_sql.Target(project="a-project", instance="a-db", database="velib", bucket="a-bucket"),
        api=api,
        bucket=bucket,
        poll_seconds=0.0,
    )


async def test_the_file_is_uploaded_imported_by_the_database_itself_and_then_deleted(
    tmp_path: pathlib.Path,
) -> None:
    file = tmp_path / "rows.csv.gz"
    file.write_bytes(b"x")
    api = FakeAdminApi(
        [
            FakeResponse({"name": "op-1", "status": "PENDING"}),
            FakeResponse({"name": "op-1", "status": "RUNNING"}),
            FakeResponse({"name": "op-1", "status": "DONE"}),
        ]
    )
    bucket = FakeBucket()

    await importer(api, bucket).import_csv(file, "backfill_stage_x", ["a", "b"])

    start, *polls = api.calls
    assert start[:2] == (
        "POST",
        "https://sqladmin.googleapis.com/v1/projects/a-project/instances/a-db/import",
    )
    assert start[2] == {
        "importContext": {
            "fileType": "CSV",
            "uri": "gs://a-bucket/backfill_stage_x/rows.csv.gz",
            "database": "velib",
            "csvImportOptions": {
                "table": "backfill_stage_x",
                "columns": ["a", "b"],
                "quoteCharacter": "22",
                "escapeCharacter": "22",
            },
        }
    }
    assert [call[:2] for call in polls] == [
        ("GET", "https://sqladmin.googleapis.com/v1/projects/a-project/operations/op-1")
    ] * 2
    assert bucket.uploaded == bucket.deleted == ["backfill_stage_x/rows.csv.gz"]


async def test_a_failed_import_raises_with_the_databases_own_message_and_still_deletes_the_file(
    tmp_path: pathlib.Path,
) -> None:
    file = tmp_path / "rows.csv.gz"
    file.write_bytes(b"x")
    failed = {
        "name": "op-1",
        "status": "DONE",
        "error": {"errors": [{"code": "ERROR_RDBMS", "message": "invalid input syntax"}]},
    }
    api = FakeAdminApi([FakeResponse({"name": "op-1", "status": "PENDING"}), FakeResponse(failed)])
    bucket = FakeBucket()

    with pytest.raises(cloud_sql.ImportFailedError, match="invalid input syntax"):
        await importer(api, bucket).import_csv(file, "backfill_stage_x", ["a"])

    assert bucket.deleted == ["backfill_stage_x/rows.csv.gz"]


async def test_an_import_waits_its_turn_when_the_instance_is_busy_with_another_operation(
    tmp_path: pathlib.Path,
) -> None:
    file = tmp_path / "rows.csv.gz"
    file.write_bytes(b"x")
    busy = FakeResponse({"error": {"code": 409, "message": "operation in progress"}}, status=409)
    api = FakeAdminApi([busy, FakeResponse({"name": "op-2", "status": "DONE"})])

    await importer(api, FakeBucket()).import_csv(file, "backfill_stage_x", ["a"])

    assert [call[0] for call in api.calls] == ["POST", "POST"]


async def test_a_second_load_of_the_same_table_is_refused_while_the_first_is_running(
    session_factory: SessionFactory,
) -> None:
    async with bulk_save.only_run(session_factory, StationStatus):
        with pytest.raises(bulk_save.AlreadyRunningError):
            async with bulk_save.only_run(session_factory, StationStatus):
                pass
        # Another table's load is free to run at the same time.
        async with bulk_save.only_run(session_factory, WeatherForecast):
            pass

    # Once the first has ended, the table is free again.
    async with bulk_save.only_run(session_factory, StationStatus):
        pass


async def test_an_instance_that_stays_busy_fails_the_import_instead_of_waiting_for_ever(
    tmp_path: pathlib.Path,
) -> None:
    file = tmp_path / "rows.csv.gz"
    file.write_bytes(b"x")
    busy = {"error": {"code": 409, "message": "operation in progress"}}
    api = FakeAdminApi([FakeResponse(busy, status=409) for _ in range(5)])
    bucket = FakeBucket()
    stuck = cloud_sql.CloudSqlImporter(
        cloud_sql.Target(project="a-project", instance="a-db", database="velib", bucket="a-bucket"),
        api=api,
        bucket=bucket,
        poll_seconds=0.0,
        busy_tries=3,
    )

    with pytest.raises(cloud_sql.ImportFailedError, match="busy"):
        await stuck.import_csv(file, "backfill_stage_x", ["a"])

    assert len(api.calls) == 3
    assert bucket.deleted == ["backfill_stage_x/rows.csv.gz"]


@pytest.mark.parametrize("loader", ["stations", "flows", "weather"])
async def test_each_bulk_loader_refuses_to_start_while_another_load_of_its_table_runs(
    loader: str, session_factory: SessionFactory, tmp_path: pathlib.Path
) -> None:
    write_hugging_face(tmp_path, snapshots())
    async with weather_fake().client() as client:
        await backfill_weather.fetch_runs(RUN, RUN, client=client, folder=tmp_path, pause_seconds=0)
    importer = FileImporter(session_factory)
    bulk = bulk_save.Bulk(importer, tmp_path / "stage", session_factory)
    runs = {
        "stations": (
            StationStatus,
            lambda: stations.backfill_stations(
                tmp_path, DAY, DAY, before=LATER, session_factory=session_factory, bulk=bulk
            ),
        ),
        "flows": (
            Flow,
            lambda: backfill_flows.backfill_flows(
                tmp_path, DAY, DAY, before=LATER, session_factory=session_factory, bulk=bulk
            ),
        ),
        "weather": (
            WeatherForecast,
            lambda: backfill_weather.load_runs(
                RUN, RUN, folder=tmp_path, session_factory=session_factory, before=LATER, bulk=bulk
            ),
        ),
    }
    model, run = runs[loader]

    async with bulk_save.only_run(session_factory, model):
        with pytest.raises(bulk_save.AlreadyRunningError):
            await run()

    # It stopped before sending or logging anything, and runs normally once the table is free.
    assert importer.files == []
    assert await log_rows(session_factory) == []
    assert await run() > 0
