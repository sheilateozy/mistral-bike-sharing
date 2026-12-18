"""`query_data` on a real Postgres: it reads, it can't write, and a slow query is cut."""

import asyncio
import datetime
import time

import pytest
import sqlalchemy
import sqlalchemy.event
import sqlalchemy.ext.asyncio

from tests.agent.station_agent.conftest import READER, REPLAY, SCRATCH
from velib.agent.station_agent.tools import run_sql

# The run's clock each query is given. The scratch tables don't read it.
AS_OF = datetime.datetime(2026, 11, 28, 0, 30, tzinfo=datetime.UTC)


# Statements that end the transaction or reset every setting, so the run's clock with it.
WIPES_THE_CLOCK = frozenset({"commit", "rollback", "reset all"})


async def set_up(runner: run_sql.QueryRunner, setting: str) -> None:
    """Run `setting` straight on the runner, with no gate in front.

    A statement that also wipes the run's clock gives no rows: the runner reads
    the clock back after each query.
    """
    if setting in WIPES_THE_CLOCK:
        with pytest.raises(run_sql.QueryFailed, match="changed a database setting"):
            await runner.run(setting, as_of=AS_OF)
    else:
        await runner.run(setting, as_of=AS_OF)


def count_rides(database_url: str) -> int:
    """How many rows the scratch `rides` table holds, read on a separate connection."""
    engine = sqlalchemy.create_engine(database_url)
    with engine.connect() as connection:
        count = connection.scalar(sqlalchemy.text("SELECT count(*) FROM review_scratch.rides"))
    engine.dispose()
    return count


async def test_a_select_returns_its_columns_and_every_row(runner: run_sql.QueryRunner) -> None:
    result = await runner.run(
        "select day, pickups from rides where station_id = 7 order by day", as_of=AS_OF
    )
    assert result.columns == ["day", "pickups"]
    assert result.rows == [["2026-11-25", 10], ["2026-11-26", 20], ["2026-11-27", 30]]


async def test_percent_signs_colons_and_casts_reach_the_database_as_written(
    runner: run_sql.QueryRunner,
) -> None:
    result = await runner.run(
        "select note, day::text as d, ':x' as tag from rides where note like '%full%' limit 1",
        as_of=AS_OF,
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
    runner: run_sql.QueryRunner, database_url: str, write: str
) -> None:
    with pytest.raises(run_sql.QueryFailed, match="read-only transaction"):
        await runner.run(write, as_of=AS_OF)
    assert count_rides(database_url) == 3
    assert (await runner.run("select pickups from rides order by day", as_of=AS_OF)).rows == [
        [10],
        [20],
        [30],
    ]


async def test_a_slow_query_is_cut_at_the_time_limit(
    query_engine: sqlalchemy.ext.asyncio.AsyncEngine,
) -> None:
    quick = run_sql.QueryRunner(
        query_engine, (SCRATCH,), timeout=datetime.timedelta(milliseconds=300)
    )
    started = time.monotonic()
    with pytest.raises(run_sql.QueryFailed, match=r"stopped this query after 0\.3 seconds"):
        await quick.run("select pg_sleep(30)", as_of=AS_OF)
    assert time.monotonic() - started < 10


async def test_a_query_cannot_lift_its_own_time_limit(
    query_engine: sqlalchemy.ext.asyncio.AsyncEngine,
) -> None:
    """A query that sets the limit to "none" and then sleeps is still cut at the limit."""
    quick = run_sql.QueryRunner(
        query_engine, (SCRATCH,), timeout=datetime.timedelta(milliseconds=300)
    )
    started = time.monotonic()
    with pytest.raises(run_sql.QueryFailed, match="stopped this query"):
        await quick.run(
            "select pg_sleep(30) from (select set_config('statement_timeout', '0', true)) lifted",
            as_of=AS_OF,
        )
    assert time.monotonic() - started < 10


async def test_the_time_limit_is_30_seconds_unless_told_otherwise(
    runner: run_sql.QueryRunner,
) -> None:
    result = await runner.run("select current_setting('statement_timeout')", as_of=AS_OF)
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
    runner: run_sql.QueryRunner, database_url: str, two_statements: str
) -> None:
    with pytest.raises(run_sql.QueryFailed, match="multiple commands"):
        await runner.run(two_statements, as_of=AS_OF)
    assert count_rides(database_url) == 3
    tables = await runner.run(
        "select count(*) from information_schema.tables where table_name = 'escaped'",
        as_of=AS_OF,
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
    runner: run_sql.QueryRunner, database_url: str, setting: str
) -> None:
    await set_up(runner, setting)
    assert (await runner.run("select current_setting('statement_timeout')", as_of=AS_OF)).rows == [
        ["30s"]
    ]
    with pytest.raises(run_sql.QueryFailed, match="read-only transaction"):
        await runner.run("delete from rides", as_of=AS_OF)
    assert count_rides(database_url) == 3


async def test_a_lock_one_query_takes_is_gone_before_the_next(runner: run_sql.QueryRunner) -> None:
    # A session-level lock outlives a rollback, so only a fresh connection drops it.
    await runner.run("select pg_advisory_lock(42)", as_of=AS_OF)
    held = await runner.run(
        "select count(*) from pg_locks where locktype = 'advisory'", as_of=AS_OF
    )
    assert held.rows == [[0]]


async def test_times_come_back_in_utc_whatever_the_logins_time_zone(database_url: str) -> None:
    engine = run_sql.make_query_engine(f"{database_url}?options=-c%20timezone%3DEurope/Paris")
    result = await run_sql.QueryRunner(engine, schemas=("public",)).run(
        "select timestamptz '2026-11-28 01:30+01', (timestamptz '2026-11-28 00:30+01')::date",
        as_of=AS_OF,
    )
    await engine.dispose()
    assert result.rows == [["2026-11-28 00:30 UTC = 01:30 on Sat 28 Nov in Paris", "2026-11-27"]]


async def test_a_time_gives_the_paris_day_and_hour_winter_and_summer(
    runner: run_sql.QueryRunner,
) -> None:
    result = await runner.run(
        "select timestamptz '2026-12-05 23:15+00', timestamptz '2026-07-01 10:00+00',"
        " timestamp '2026-12-05 23:15', timestamptz '9999-12-31 23:30+00'",
        as_of=AS_OF,
    )
    assert result.rows == [
        [
            "2026-12-05 23:15 UTC = 00:15 on Sun 6 Dec in Paris",
            "2026-07-01 10:00 UTC = 12:00 on Wed 1 Jul in Paris",
            "2026-12-05T23:15:00",
            "9999-12-31T23:30:00+00:00",
        ]
    ]


def test_named_rows_put_each_column_name_beside_its_value() -> None:
    result = run_sql.QueryResult(
        columns=["ts", "bikes", "ts", "ts"], rows=[["a", 3, "b", "e"], ["c", 0, "d", "f"]]
    )
    assert result.named_rows() == [
        {"ts": "a", "bikes": 3, "ts_2": "b", "ts_3": "e"},
        {"ts": "c", "bikes": 0, "ts_2": "d", "ts_3": "f"},
    ]


async def test_a_query_cannot_switch_its_own_transaction_back_to_read_write(
    runner: run_sql.QueryRunner,
) -> None:
    with pytest.raises(run_sql.QueryFailed, match="read-write mode"):
        await runner.run("set transaction read write", as_of=AS_OF)


async def test_a_bare_table_name_is_read_from_the_schemas_the_caller_names(
    query_engine: sqlalchemy.ext.asyncio.AsyncEngine,
) -> None:
    live = run_sql.QueryRunner(query_engine, schemas=(SCRATCH,))
    replay = run_sql.QueryRunner(query_engine, schemas=(REPLAY, SCRATCH))
    assert (await live.run("select count(*) from rides", as_of=AS_OF)).rows == [[3]]
    assert (await replay.run("select count(*) from rides", as_of=AS_OF)).rows == [[2]]


async def test_a_schema_name_is_quoted_not_run(
    query_engine: sqlalchemy.ext.asyncio.AsyncEngine,
) -> None:
    odd = run_sql.QueryRunner(query_engine, schemas=('x", review_scratch, "y',))
    with pytest.raises(run_sql.QueryFailed, match='relation "rides" does not exist'):
        await odd.run("select count(*) from rides", as_of=AS_OF)


async def test_a_wrong_query_comes_back_as_the_databases_own_words(
    runner: run_sql.QueryRunner,
) -> None:
    with pytest.raises(run_sql.QueryFailed) as failure:
        await runner.run("select pickup from rides", as_of=AS_OF)
    assert 'column "pickup" does not exist' in str(failure.value)
    assert "pickups" in str(failure.value)  # Postgres's hint names the real column
    assert "postgresql" not in str(failure.value)  # no connection details


async def test_every_kind_of_value_comes_back_json_safe(runner: run_sql.QueryRunner) -> None:
    result = await runner.run(
        "select 2.50::numeric, 7::numeric, avg(pickups), 'NaN'::float8, 'infinity'::float8,"
        " null::int, timestamptz '2026-11-28 01:30+01', date '2026-11-28', interval '90 minutes',"
        " array[1, 2], '{\"a\": 1.5}'::jsonb, 'abc'::bytea, true, time '06:00',"
        " gen_random_uuid()::text <> '' from rides",
        as_of=AS_OF,
    )
    assert result.rows == [
        [
            2.5,
            7,
            20,
            "NaN",
            "Infinity",
            None,
            "2026-11-28 00:30 UTC = 01:30 on Sat 28 Nov in Paris",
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
    assert run_sql.QueryResult.model_validate_json(result.model_dump_json()) == result


async def test_a_statement_that_returns_no_rows_gives_an_empty_result(
    runner: run_sql.QueryRunner,
) -> None:
    result = await runner.run("set local work_mem = '8MB'", as_of=AS_OF)
    assert (result.columns, result.rows) == ([], [])


async def test_there_is_no_row_cap(runner: run_sql.QueryRunner) -> None:
    result = await runner.run("select n from generate_series(1, 5000) as n", as_of=AS_OF)
    assert len(result.rows) == 5000


async def test_a_database_that_cannot_be_reached_is_reported_without_its_address() -> None:
    engine = run_sql.make_query_engine("postgresql+psycopg://nobody:hunter2@127.0.0.1:1/nowhere")
    with pytest.raises(run_sql.QueryFailed) as failure:
        await run_sql.QueryRunner(engine, schemas=("public",)).run("select 1", as_of=AS_OF)
    await engine.dispose()
    assert str(failure.value) == "The database could not be reached. Try the query again."


async def test_a_database_that_goes_silent_is_given_up_on(monkeypatch: pytest.MonkeyPatch) -> None:
    """A server that accepts the connection and never answers can't hold a run for ever."""

    async def say_nothing(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.read()
        writer.close()

    server = await asyncio.start_server(say_nothing, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    engine = run_sql.make_query_engine(
        f"postgresql+psycopg://reader:secret-pw@127.0.0.1:{port}/velib"
    )
    monkeypatch.setattr(run_sql, "CONNECT_SECONDS", 0)
    monkeypatch.setattr(run_sql, "GRACE_SECONDS", 0.2)
    silent = run_sql.QueryRunner(engine, (SCRATCH,), timeout=datetime.timedelta(milliseconds=100))
    started = time.monotonic()
    try:
        with pytest.raises(run_sql.QueryFailed, match="did not answer in time") as failure:
            await silent.run("select 1", as_of=AS_OF)
    finally:
        await engine.dispose()
        server.close()
    assert time.monotonic() - started < 5
    assert "secret-pw" not in str(failure.value)
    assert "127.0.0.1" not in str(failure.value)


# --- The six ways out, tried as a login that is no superuser and has no write privilege.
# `runner.run` is the database's own limits with no parser in front, so these prove
# the read-only transaction and the fresh connection hold on their own.


def leftovers(database_url: str) -> dict[str, int]:
    """What a query that got out would leave behind, counted as the superuser."""
    counts = {
        "large_objects": "SELECT count(*) FROM pg_largeobject_metadata",
        "role_settings": (
            "SELECT count(*) FROM pg_db_role_setting s JOIN pg_roles r ON r.oid = s.setrole "
            "WHERE r.rolname = 'review_reader'"
        ),
        "advisory_locks": "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory'",
        "rides": "SELECT count(*) FROM review_scratch.rides",
        "escaped_tables": (
            "SELECT count(*) FROM information_schema.tables WHERE table_name = 'escaped'"
        ),
    }
    engine = sqlalchemy.create_engine(database_url)
    with engine.connect() as connection:
        found = {name: connection.scalar(sqlalchemy.text(query)) for name, query in counts.items()}
    engine.dispose()
    return found


NOTHING_LEFT = {
    "large_objects": 0,
    "role_settings": 0,
    "advisory_locks": 0,
    "rides": 3,
    "escaped_tables": 0,
}


async def test_the_runner_is_logged_in_as_a_role_that_is_no_superuser(
    runner: run_sql.QueryRunner,
) -> None:
    who = await runner.run(
        "select current_user, rolsuper, has_table_privilege('review_scratch.rides', 'INSERT') "
        "from pg_roles where rolname = current_user",
        as_of=AS_OF,
    )
    assert who.rows == [[READER, False, False]]


@pytest.mark.parametrize(
    ("way_out", "refusal"),
    [
        # 1. Two statements in one string.
        ("select 1; delete from rides", "multiple commands"),
        ("select 1; select lo_create(0)", "multiple commands"),
        # 2. Switching the transaction back to read-write.
        ("set transaction read write", "read-write mode"),
        ("set transaction_read_only = off", "read-write mode"),
        ("select set_config('transaction_read_only', 'off', true)", "read-write mode"),
        # 3. Large objects, which would stay and could fill the disk.
        ("select lo_create(0)", "read-only transaction"),
        ("select lo_from_bytea(0, 'x')", "read-only transaction"),
        # 4. Removing the login's own defaults for good.
        (
            "alter role current_user set default_transaction_read_only = off",
            "read-only transaction",
        ),
        (f"alter role {READER} set statement_timeout = 0", "read-only transaction"),
        # 6. Leaving the transaction first.
        ("commit; create table review_scratch.escaped (n int)", "multiple commands"),
        ("begin; delete from rides", "multiple commands"),
        ("rollback; begin; delete from rides; commit", "multiple commands"),
    ],
)
async def test_a_way_out_of_the_read_only_transaction_is_refused_and_leaves_nothing(
    runner: run_sql.QueryRunner, database_url: str, way_out: str, refusal: str
) -> None:
    with pytest.raises(run_sql.QueryFailed, match=refusal):
        await runner.run(way_out, as_of=AS_OF)
    assert leftovers(database_url) == NOTHING_LEFT


@pytest.mark.parametrize(
    "setting",
    [
        "set local statement_timeout = 0",
        "set local transaction_read_only = on",
        "reset all",
        "reset statement_timeout",
        "begin",
        "rollback",
        "select pg_advisory_lock(1)",
        "select pg_advisory_xact_lock(2)",
    ],
)
async def test_a_setting_a_query_may_change_is_gone_with_its_connection(
    runner: run_sql.QueryRunner, database_url: str, setting: str
) -> None:
    """Some statements are allowed inside a read-only transaction. None outlives it."""
    await set_up(runner, setting)
    assert (await runner.run("select current_setting('statement_timeout')", as_of=AS_OF)).rows == [
        ["30s"]
    ]
    with pytest.raises(run_sql.QueryFailed, match="read-only transaction"):
        await runner.run("delete from rides", as_of=AS_OF)
    with pytest.raises(run_sql.QueryFailed, match="read-only transaction"):
        await runner.run("select lo_create(0)", as_of=AS_OF)
    assert leftovers(database_url) == NOTHING_LEFT


async def test_every_query_gets_a_connection_of_its_own(runner: run_sql.QueryRunner) -> None:
    first = await runner.run("select pg_backend_pid()", as_of=AS_OF)
    second = await runner.run("select pg_backend_pid()", as_of=AS_OF)
    assert first.rows != second.rows
    open_now = await runner.run(
        "select count(*) from pg_stat_activity where usename = current_user",
        as_of=AS_OF,
    )
    assert open_now.rows == [[1]]


async def test_no_more_queries_run_at_once_than_the_cap(
    query_engine: sqlalchemy.ext.asyncio.AsyncEngine,
) -> None:
    two = run_sql.QueryRunner(query_engine, (SCRATCH,), at_once=2)
    # Each query waits a little, then counts this login's open connections.
    counting = (
        "select count(*) from pg_stat_activity, (select pg_sleep(0.2)) wait "
        "where usename = current_user"
    )
    results = await asyncio.gather(*(two.run(counting, as_of=AS_OF) for _ in range(8)))
    assert max(result.rows[0][0] for result in results) == 2


def test_four_queries_at_once_unless_told_otherwise() -> None:
    assert run_sql.QUERIES_AT_ONCE == 4


def test_a_bare_name_finds_the_first_schema_of_the_search_path_that_has_it() -> None:
    readable = run_sql.Readable(
        ("public", "agent"),
        {"public": {"needs": False, "stations": True}, "agent": {"needs": True, "plans": True}},
    )
    # public comes first and has needs, which the login may not read: agent's is never found.
    assert not readable.allows(None, "needs", frozenset())
    assert readable.allows(None, "plans", frozenset())
    assert readable.allows("agent", "needs", frozenset())
    assert not readable.allows("other", "needs", frozenset())
    assert readable.allows(None, "listed", frozenset({"listed"}))
    assert not readable.allows(None, "listed", frozenset())


async def test_the_catalog_read_runs_read_only_and_inside_the_time_limit(
    query_engine: sqlalchemy.ext.asyncio.AsyncEngine,
) -> None:
    """Its connection is bounded before it reads, like every query the agent sends."""
    seen: list[tuple[int, str, object]] = []

    def note(
        connection: sqlalchemy.Connection,
        cursor: object,
        statement: str,
        parameters: object,
        context: object,
        executemany: object,
    ) -> None:
        del cursor, context, executemany
        seen.append((id(connection.connection.dbapi_connection), statement, parameters))

    sqlalchemy.event.listen(query_engine.sync_engine, "before_cursor_execute", note)
    try:
        await run_sql.QueryRunner(query_engine, (SCRATCH,)).readable()
    finally:
        sqlalchemy.event.remove(query_engine.sync_engine, "before_cursor_execute", note)
    (read_at,) = [at for at, (_, text, _) in enumerate(seen) if "pg_class" in text]
    on_its_connection = [
        str(parameters)
        for connection, text, parameters in seen[:read_at]
        if connection == seen[read_at][0] and "set_config" in text
    ]
    assert any(
        "transaction_read_only" in params and "statement_timeout" in params and "30000" in params
        for params in on_its_connection
    )
