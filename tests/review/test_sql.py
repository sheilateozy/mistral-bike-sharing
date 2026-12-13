"""`query_data` on a real Postgres: it reads, it can't write, and a slow query is cut."""

import asyncio
import datetime
import time

import pytest
import sqlalchemy
import sqlalchemy.ext.asyncio

from tests.review.conftest import REPLAY, SCRATCH
from velib.agent.review import sql


def count_rides(database_url: str) -> int:
    """How many rows the scratch `rides` table holds, read on a separate connection."""
    engine = sqlalchemy.create_engine(database_url)
    with engine.connect() as connection:
        count = connection.scalar(sqlalchemy.text("SELECT count(*) FROM review_scratch.rides"))
    engine.dispose()
    return count


async def test_a_select_returns_its_columns_and_every_row(runner: sql.QueryRunner) -> None:
    result = await runner.run("select day, pickups from rides where station_id = 7 order by day")
    assert result.columns == ["day", "pickups"]
    assert result.rows == [["2026-11-25", 10], ["2026-11-26", 20], ["2026-11-27", 30]]


async def test_percent_signs_colons_and_casts_reach_the_database_as_written(
    runner: sql.QueryRunner,
) -> None:
    result = await runner.run(
        "select note, day::text as d, ':x' as tag from rides where note like '%full%' limit 1"
    )
    assert result.rows == [["50% full", "2026-11-25", ":x"]]


@pytest.mark.parametrize(
    "write",
    [
        "insert into rides values (7, '2026-12-01', 1, 'x')",
        "update rides set pickups = 0",
        "delete from rides",
        "with gone as (delete from rides returning 1) select count(*) from gone",
        "create table review_scratch.made_by_the_llm (n int)",
        "drop table rides",
        "truncate rides",
    ],
)
async def test_a_write_fails_and_changes_nothing(
    runner: sql.QueryRunner, database_url: str, write: str
) -> None:
    with pytest.raises(sql.QueryFailed, match="read-only transaction"):
        await runner.run(write)
    assert count_rides(database_url) == 3
    assert (await runner.run("select pickups from rides order by day")).rows == [[10], [20], [30]]


async def test_a_slow_query_is_cut_at_the_time_limit(
    query_engine: sqlalchemy.ext.asyncio.AsyncEngine,
) -> None:
    quick = sql.QueryRunner(query_engine, (SCRATCH,), timeout=datetime.timedelta(milliseconds=300))
    started = time.monotonic()
    with pytest.raises(sql.QueryFailed, match=r"stopped this query after 0\.3 seconds"):
        await quick.run("select pg_sleep(30)")
    assert time.monotonic() - started < 10


async def test_a_query_cannot_lift_its_own_time_limit(
    query_engine: sqlalchemy.ext.asyncio.AsyncEngine,
) -> None:
    """A query that sets the limit to "none" and then sleeps is still cut at the limit."""
    quick = sql.QueryRunner(query_engine, (SCRATCH,), timeout=datetime.timedelta(milliseconds=300))
    started = time.monotonic()
    with pytest.raises(sql.QueryFailed, match="stopped this query"):
        await quick.run(
            "select pg_sleep(30) from (select set_config('statement_timeout', '0', true)) lifted"
        )
    assert time.monotonic() - started < 10


async def test_the_time_limit_is_30_seconds_unless_told_otherwise(runner: sql.QueryRunner) -> None:
    result = await runner.run("select current_setting('statement_timeout')")
    assert result.rows == [["30s"]]


@pytest.mark.parametrize(
    "two_statements",
    [
        "select 1; select 2",
        "commit; create table review_scratch.escaped (n int)",
        "set transaction read write; delete from rides",
    ],
)
async def test_two_statements_in_one_call_are_refused(
    runner: sql.QueryRunner, database_url: str, two_statements: str
) -> None:
    with pytest.raises(sql.QueryFailed, match="multiple commands"):
        await runner.run(two_statements)
    assert count_rides(database_url) == 3
    tables = await runner.run(
        "select count(*) from information_schema.tables where table_name = 'escaped'"
    )
    assert tables.rows == [[0]]


@pytest.mark.parametrize(
    "setting",
    [
        "set statement_timeout = 0",
        "set default_transaction_read_only = off",
        "select set_config('statement_timeout', '0', false)",
        "commit",
    ],
)
async def test_what_one_query_sets_does_not_reach_the_next(
    runner: sql.QueryRunner, database_url: str, setting: str
) -> None:
    await runner.run(setting)
    assert (await runner.run("select current_setting('statement_timeout')")).rows == [["30s"]]
    with pytest.raises(sql.QueryFailed, match="read-only transaction"):
        await runner.run("delete from rides")
    assert count_rides(database_url) == 3


async def test_a_lock_one_query_takes_is_gone_before_the_next(runner: sql.QueryRunner) -> None:
    # A session-level lock outlives a rollback, so only a fresh connection drops it.
    await runner.run("select pg_advisory_lock(42)")
    held = await runner.run("select count(*) from pg_locks where locktype = 'advisory'")
    assert held.rows == [[0]]


async def test_times_come_back_in_utc_whatever_the_logins_time_zone(database_url: str) -> None:
    engine = sql.make_query_engine(f"{database_url}?options=-c%20timezone%3DEurope/Paris")
    result = await sql.QueryRunner(engine, schemas=("public",)).run(
        "select timestamptz '2026-11-28 01:30+01', (timestamptz '2026-11-28 00:30+01')::date"
    )
    await engine.dispose()
    assert result.rows == [["2026-11-28T00:30:00+00:00", "2026-11-27"]]


async def test_a_query_cannot_switch_its_own_transaction_back_to_read_write(
    runner: sql.QueryRunner,
) -> None:
    with pytest.raises(sql.QueryFailed, match="read-write mode"):
        await runner.run("set transaction read write")


async def test_a_bare_table_name_is_read_from_the_schemas_the_caller_names(
    query_engine: sqlalchemy.ext.asyncio.AsyncEngine,
) -> None:
    live = sql.QueryRunner(query_engine, schemas=(SCRATCH,))
    replay = sql.QueryRunner(query_engine, schemas=(REPLAY, SCRATCH))
    assert (await live.run("select count(*) from rides")).rows == [[3]]
    assert (await replay.run("select count(*) from rides")).rows == [[2]]


async def test_a_schema_name_is_quoted_not_run(
    query_engine: sqlalchemy.ext.asyncio.AsyncEngine,
) -> None:
    odd = sql.QueryRunner(query_engine, schemas=('x", review_scratch, "y',))
    with pytest.raises(sql.QueryFailed, match='relation "rides" does not exist'):
        await odd.run("select count(*) from rides")


async def test_a_wrong_query_comes_back_as_the_databases_own_words(
    runner: sql.QueryRunner,
) -> None:
    with pytest.raises(sql.QueryFailed) as failure:
        await runner.run("select pickup from rides")
    assert 'column "pickup" does not exist' in str(failure.value)
    assert "pickups" in str(failure.value)  # Postgres's hint names the real column
    assert "postgresql" not in str(failure.value)  # no connection details


async def test_every_kind_of_value_comes_back_json_safe(runner: sql.QueryRunner) -> None:
    result = await runner.run(
        "select 2.50::numeric, 7::numeric, avg(pickups), 'NaN'::float8, 'infinity'::float8,"
        " null::int, timestamptz '2026-11-28 01:30+01', date '2026-11-28', interval '90 minutes',"
        " array[1, 2], '{\"a\": 1.5}'::jsonb, 'abc'::bytea, true, time '06:00',"
        " gen_random_uuid()::text <> '' from rides"
    )
    assert result.rows == [
        [
            2.5,
            7,
            20,
            "NaN",
            "Infinity",
            None,
            "2026-11-28T00:30:00+00:00",
            "2026-11-28",
            "1:30:00",
            [1, 2],
            {"a": 1.5},
            "616263",
            True,
            "06:00:00",
            True,
        ]
    ]
    assert sql.QueryResult.model_validate_json(result.model_dump_json()) == result


async def test_a_statement_that_returns_no_rows_gives_an_empty_result(
    runner: sql.QueryRunner,
) -> None:
    result = await runner.run("set local work_mem = '8MB'")
    assert (result.columns, result.rows) == ([], [])


async def test_there_is_no_row_cap(runner: sql.QueryRunner) -> None:
    result = await runner.run("select n from generate_series(1, 5000) as n")
    assert len(result.rows) == 5000


async def test_a_database_that_cannot_be_reached_is_reported_without_its_address() -> None:
    engine = sql.make_query_engine("postgresql+psycopg://nobody:hunter2@127.0.0.1:1/nowhere")
    with pytest.raises(sql.QueryFailed) as failure:
        await sql.QueryRunner(engine, schemas=("public",)).run("select 1")
    await engine.dispose()
    assert str(failure.value) == "The database could not be reached. Try the query again."


async def test_a_database_that_goes_silent_is_given_up_on(monkeypatch: pytest.MonkeyPatch) -> None:
    """A server that accepts the connection and never answers can't hold a run for ever."""

    async def say_nothing(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.read()
        writer.close()

    server = await asyncio.start_server(say_nothing, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    engine = sql.make_query_engine(f"postgresql+psycopg://reader:secret-pw@127.0.0.1:{port}/velib")
    monkeypatch.setattr(sql, "CONNECT_SECONDS", 0)
    monkeypatch.setattr(sql, "GRACE_SECONDS", 0.2)
    silent = sql.QueryRunner(engine, (SCRATCH,), timeout=datetime.timedelta(milliseconds=100))
    started = time.monotonic()
    try:
        with pytest.raises(sql.QueryFailed, match="did not answer in time") as failure:
            await silent.run("select 1")
    finally:
        await engine.dispose()
        server.close()
    assert time.monotonic() - started < 5
    assert "secret-pw" not in str(failure.value)
    assert "127.0.0.1" not in str(failure.value)
