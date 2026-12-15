"""The data cutoff: through schema `asof`, a replay login never reads a row known after the clock.

A database set up like live (no superuser, a login that runs the migrations and
owns the tables) gets rows before, at and after one clock in every table the
LLM may read. Every row after the clock carries a poison value: a number of
987,654,321 or 31,999, a text with FUTURE, or a time in 2099. A login in
`llm_asof_ro` then asks through the real runner, with the real gate, every way
we could think of. No poison may come back, and the rows at the clock must.
"""

import contextlib
import datetime
import importlib.resources
import re
import secrets
from collections.abc import AsyncIterator, Generator, Iterator
from typing import Any

import alembic.command
import psycopg.errors
import pytest
import sqlalchemy
import sqlalchemy.exc
import sqlalchemy.ext.asyncio
import sqlalchemy.pool
import testcontainers.community.postgres
import testcontainers.core.config

import velib
from tests.conftest import alembic_config
from velib.agent.review import queries, sql, statement

# ruff: noqa: S608 - every statement here is built from names in this file or the catalog

CLOCK = datetime.datetime(2026, 12, 10, 1, 30, tzinfo=datetime.UTC)
C = "timestamptz '2026-12-10 01:30+00'"
POISON = 987_654_321
POISON_SMALL = 31_999
ROLE = "llm_asof_ro"
# The revision before the hourly job's tables and views.
BEFORE_HOURLY_JOB = "d4628aaecff8"
# Agent tables that the table map names but says are not for reading: no view for them.
NOT_FOR_READING = {"agent_runs", "tool_calls"}

OLD_RUN = "11111111-0000-0000-0000-000000000001"
NOW_RUN = "11111111-0000-0000-0000-000000000002"
LATER_RUN = "11111111-0000-0000-0000-000000000003"
OLD_PLAN = "22222222-0000-0000-0000-000000000001"
NOW_PLAN = "22222222-0000-0000-0000-000000000002"
LATER_PLAN = "22222222-0000-0000-0000-000000000003"
REVIEW_RUN = "33333333-0000-0000-0000-000000000001"
# The hourly job's hours: a live one an hour before the clock, a replay set's at the
# same clock (hidden behind the live one), the live one at the clock and one after.
BEFORE_HOUR = "44444444-0000-0000-0000-000000000001"
REPLAY_HOUR = "44444444-0000-0000-0000-000000000002"
NOW_HOUR = "44444444-0000-0000-0000-000000000003"
LATER_HOUR = "44444444-0000-0000-0000-000000000004"
# The hourly job's views, added before the agent's table map names their tables. Once
# the map names them, the map test checks them like the rest.
AWAITING_THE_MAP = {"needs", "anomalies", "decisions"}

SEED = f"""
INSERT INTO stations (station_id, station_code, name, latitude, longitude, capacity,
  listed_at) VALUES
  (1, '1001', 'Station one', 48.85, 2.35, 20, '2099-01-01'),
  (2, '1002', 'Station two', 48.86, 2.36, 30, '2099-01-01'),
  ({POISON}, 'FUTURE', 'FUTURE station', 48.851, 2.351, 20, '2099-01-01');

INSERT INTO station_status_15min (station_id, ts, reading_at, bikes, docks, mechanical, ebikes,
  is_installed, is_renting, is_returning, last_reported, is_dead, readings_got, readings_empty,
  readings_full)
SELECT id, ts, ts, 5, 10, 3, 2, true, true, true, ts, false, 15, 1, 0
FROM unnest(ARRAY[1, 2]) AS id, unnest(ARRAY[{C} - interval '15 minutes', {C}]) AS ts;
INSERT INTO station_status_15min (station_id, ts, reading_at, bikes, docks, mechanical, ebikes,
  is_installed, is_renting, is_returning, last_reported, is_dead, readings_got, readings_empty,
  readings_full)
SELECT id, {C} + interval '15 minutes', '2099-01-01', {POISON}, {POISON}, {POISON}, {POISON},
       true, true, true, '2099-01-01', false, {POISON}, 0, 0
FROM unnest(ARRAY[1, 2, {POISON}]) AS id;

INSERT INTO flows_15min (station_id, ts, pickups, returns, truck_in, truck_out, steps)
SELECT id, ts, 2, 1, 0, 0, 15
FROM unnest(ARRAY[1, 2]) AS id, unnest(ARRAY[{C} - interval '15 minutes', {C}]) AS ts;
INSERT INTO flows_15min (station_id, ts, pickups, returns, truck_in, truck_out, steps)
SELECT id, {C} + interval '15 minutes', {POISON}, {POISON}, 0, 0, {POISON_SMALL}
FROM unnest(ARRAY[1, 2, {POISON}]) AS id;

INSERT INTO station_hourly (station_id, ts, flow_marks, pickups, returns, truck_in, truck_out,
  status_marks, readings_got, readings_empty, readings_full, bikes, docks, mechanical, ebikes,
  is_installed, is_renting, is_returning, is_dead, marks_out_of_service)
SELECT id, {C} - interval '30 minutes', 4, 8, 6, 0, 0, 4, 60, 5, 0, 5, 10, 3, 2,
       true, true, true, false, 0
FROM unnest(ARRAY[1, 2]) AS id
UNION ALL
SELECT id, {C} + interval '30 minutes', 4, {POISON}, {POISON}, 0, 0, 4, 60, 0, 0, {POISON},
       {POISON}, 0, 0, true, true, true, false, 0
FROM unnest(ARRAY[1, 2, {POISON}]) AS id;

INSERT INTO network_hourly (ts, stations, flow_marks, pickups, returns, truck_in, truck_out) VALUES
  ({C} - interval '30 minutes', 2, 8, 16, 12, 0, 0),
  ({C} + interval '30 minutes', 3, 12, {POISON}, {POISON}, 0, 0);

INSERT INTO station_neighbours_hourly (station_id, ts, neighbours, readings_got, readings_empty,
  readings_full, neighbours_out_of_service) VALUES
  (1, {C} - interval '30 minutes', 1, 60, 0, 0, 0),
  (1, {C} + interval '30 minutes', 2, {POISON}, 0, 0, 0);

INSERT INTO calendar_days (day, day_type, is_public_holiday, is_school_holiday)
SELECT day, 'working_day', false, false
FROM generate_series(date '2026-12-01', date '2026-12-31', interval '1 day') AS day;

INSERT INTO weather_actuals (point, target_time, latitude, longitude, temperature_c)
SELECT 0, {C} - interval '15 minutes' * n, 48.85, 2.35, 5 FROM generate_series(0, 3) AS n
UNION ALL
SELECT 0, {C} + interval '15 minutes', 48.85, 2.35, {POISON};

INSERT INTO weather_forecasts (fetched_at, point, target_time, latitude, longitude, temperature_c)
SELECT {C} - interval '40 minutes', point, {C} - interval '30 minutes' + interval '15 minutes' * n,
       lat, lon, 6
FROM (VALUES (0, 48.85, 2.35), (1, 48.90, 2.40)) AS grid (point, lat, lon),
     generate_series(0, 8) AS n
UNION ALL
SELECT {C} + interval '20 minutes', point, {C} + interval '30 minutes' + interval '15 minutes' * n,
       lat, lon, {POISON}
FROM (VALUES (0, 48.85, 2.35), ({POISON_SMALL}, 48.8501, 2.3501)) AS grid (point, lat, lon),
     generate_series(0, 8) AS n;

INSERT INTO station_neighbours (station_id, neighbour_id, distance_m) VALUES
  (1, 2, 100), (2, 1, 100), (1, {POISON}, 50), ({POISON}, 1, 50);

INSERT INTO agent.forecast_runs (forecast_run_id, source, model, settings, as_of, run_kind, label,
  started_at, finished_at, status) VALUES
  ('{OLD_RUN}', 'baseline', 'old', '{{}}', {C} - interval '1 day', 'live', NULL,
   {C} - interval '1 day' + interval '1 minute', {C} - interval '1 day' + interval '5 minutes',
   'ok'),
  ('{NOW_RUN}', 'baseline', 'now', '{{}}', {C}, 'replay', 'set1', '2099-01-01',
   '2099-01-01 00:05', 'ok'),
  ('{LATER_RUN}', 'baseline', 'FUTURE', '{{}}', {C} + interval '1 day', 'replay', 'set1',
   '2099-01-01', '2099-01-01', 'ok');

INSERT INTO agent.forecasts (forecast_run_id, source, as_of, run_kind, station_id, target,
  target_ts, hours_ahead, level, value) VALUES
  ('{OLD_RUN}', 'baseline', {C} - interval '1 day', 'live', 1, 'pickups',
   {C} - interval '1 day' + interval '30 minutes', 1, 0.50, 3),
  ('{NOW_RUN}', 'baseline', {C}, 'replay', 1, 'pickups', {C} + interval '30 minutes', 1, 0.50, 4),
  ('{LATER_RUN}', 'baseline', {C} + interval '1 day', 'replay', 1, 'pickups',
   {C} + interval '1 day' + interval '30 minutes', 1, 0.50, {POISON});

INSERT INTO agent.forecast_scores (forecast_run_id, source, as_of, run_kind, station_id, target,
  target_ts, hours_ahead, actual, middle, error) VALUES
  ('{OLD_RUN}', 'baseline', {C} - interval '1 day', 'live', 1, 'pickups',
   {C} - interval '1 day' + interval '30 minutes', 1, 3, 3, 0),
  ('{NOW_RUN}', 'baseline', {C}, 'replay', 1, 'pickups', {C} + interval '30 minutes', 1,
   {POISON}, 4, {-POISON});

INSERT INTO agent.plans (plan_run_id, station_id, run_kind, label, as_of, plan_date,
  forecast_run_id, docks, count_at_0130, station_state, target, good_low, good_high,
  turned_away_at_count, turned_away_at_target, anchor_drain_more, anchor_fill_more, draft_move,
  draft_rule, review, final_move, reason, agent_run_id, published_at) VALUES
  ('{OLD_PLAN}', 1, 'live', NULL, {C} - interval '1 day', '2026-12-09', '{OLD_RUN}', 20, 5,
   'open', 8, 7, 9, 1.0, 0.5, 9, 7, 3, 'move', 'kept', 3, 'old review', '{REVIEW_RUN}',
   {C} - interval '1 day' + interval '10 minutes'),
  ('{NOW_PLAN}', 1, 'replay', 'set1', {C}, '2026-12-10', '{NOW_RUN}', 20, 5, 'open', 8, 7, 9,
   1.0, 0.5, 9, 7, 3, 'move', 'changed', {POISON}, 'FUTURE review', '{REVIEW_RUN}',
   '2099-01-01'),
  ('{NOW_PLAN}', 2, 'replay', 'set1', {C}, '2026-12-10', '{NOW_RUN}', NULL, NULL, 'shut', NULL,
   NULL, NULL, NULL, NULL, NULL, NULL, 0, 'shut', 'not_needed', 0, 'shut by code', NULL,
   '2099-01-01'),
  ('{LATER_PLAN}', 1, 'replay', 'set1', {C} + interval '1 day', '2026-12-11', '{LATER_RUN}', 20,
   {POISON}, 'open', 8, 7, 9, 1.0, 0.5, 9, 7, 3, 'move', 'pending', NULL, 'FUTURE', NULL, NULL);

INSERT INTO agent.plan_curves (plan_run_id, station_id, start_count, turned_away, no_bike,
  no_dock) VALUES
  ('{OLD_PLAN}', 1, 0, 3, 3, 0), ('{OLD_PLAN}', 1, 1, 2, 2, 0), ('{OLD_PLAN}', 1, 2, 1, 1, 0),
  ('{NOW_PLAN}', 1, 0, 3, 3, 0),
  ('{LATER_PLAN}', 1, 0, {POISON}, {POISON}, 0);

INSERT INTO agent.plan_scores (plan_run_id, station_id, plan_date, which, start_count,
  turned_away, no_bike, no_dock) VALUES
  ('{OLD_PLAN}', 1, '2026-12-09', 'draft', 8, 1.0, 1.0, 0),
  ('{NOW_PLAN}', 1, '2026-12-10', 'perfect', 8, {POISON}, {POISON}, 0);

INSERT INTO agent.agent_hours (hour_id, clock, run_kind, label, status, why, forecast_run_id,
  started_at, finished_at) VALUES
  ('{BEFORE_HOUR}', {C} - interval '1 hour', 'live', NULL, 'ok', NULL, '{OLD_RUN}',
   {C} - interval '50 minutes', {C} - interval '45 minutes'),
  ('{REPLAY_HOUR}', {C} - interval '1 hour', 'replay', 'FUTURE set', 'ok', 'FUTURE', '{OLD_RUN}',
   '2099-01-01', '2099-01-01'),
  ('{NOW_HOUR}', {C}, 'live', NULL, 'running', NULL, '{NOW_RUN}', {C} + interval '9 minutes',
   NULL),
  ('{LATER_HOUR}', {C} + interval '1 hour', 'live', NULL, 'ok', 'FUTURE', '{LATER_RUN}',
   '2099-01-01', '2099-01-01');

INSERT INTO agent.needs (hour_id, clock, station_id, status, rank, name, bikes_now, docks,
  direction, bikes_needed, by_when, deadline_ts, chance, riders_expected, steps, state, threshold,
  sizing_rule) VALUES
  ('{BEFORE_HOUR}', {C} - interval '1 hour', 1, 'listed', 1, 'Station one', 1, 20, 'add_bikes', 4,
   'now', {C} - interval '1 hour', 0.6, 5, '[]', '{{}}', 0.30, 'rule'),
  ('{REPLAY_HOUR}', {C} - interval '1 hour', 1, 'listed', 1, 'FUTURE', 1, 20, 'add_bikes',
   {POISON}, 'now', '2099-01-01', 0.6, {POISON}, '[]', '{{}}', 0.30, 'FUTURE'),
  ('{NOW_HOUR}', {C}, 2, 'listed', 1, 'Station two', 29, 30, 'remove_bikes', 6, 'now', {C}, 0.7, 8,
   '[]', '{{}}', 0.30, 'rule'),
  ('{LATER_HOUR}', {C} + interval '1 hour', 1, 'listed', 1, 'FUTURE', {POISON}, 20, 'add_bikes',
   {POISON}, 'now', '2099-01-01', 0.6, {POISON}, '[]', '{{}}', 0.30, 'FUTURE');

INSERT INTO agent.anomalies (hour_id, clock, station_id, kind, forecast_run_id, trips_real,
  trips_bottom, trips_middle, trips_top, pickups_real, pickups_bottom, pickups_middle, pickups_top,
  outcome, explained) VALUES
  ('{BEFORE_HOUR}', {C} - interval '1 hour', 1, 'quiet', '{OLD_RUN}', 0, 4, 9, 15, 0, 2, 4.5, 8,
   'sent', 'explained'),
  ('{REPLAY_HOUR}', {C} - interval '1 hour', 1, 'surge', '{OLD_RUN}', {POISON}, 4, 9, 15,
   {POISON}, 2, 4.5, 8, 'sent', 'explained'),
  ('{NOW_HOUR}', {C}, 2, 'quiet', '{NOW_RUN}', 1, 4, 9, 15, 0, 2, 4.5, 8, 'sent', NULL),
  ('{LATER_HOUR}', {C} + interval '1 hour', 1, 'surge', '{LATER_RUN}', {POISON}, 4, 9, 15,
   {POISON}, 2, 4.5, 8, 'sent', NULL);

INSERT INTO agent.decisions (hour_id, clock, station_id, source, agent_run_id, on_need_list,
  anomaly_fired, decision, direction, bikes_needed, by_when, deadline_ts, reason, reports,
  saved_at) VALUES
  ('{BEFORE_HOUR}', {C} - interval '1 hour', 1, 'fallback', NULL, true, true, NULL, 'add_bikes', 4,
   'now', {C} - interval '1 hour', NULL, '[]', {C} - interval '46 minutes'),
  ('{REPLAY_HOUR}', {C} - interval '1 hour', 1, 'fallback', NULL, true, true, NULL, 'add_bikes',
   {POISON}, 'now', '2099-01-01', 'FUTURE', '["FUTURE"]', '2099-01-01'),
  ('{NOW_HOUR}', {C}, 2, 'fallback', NULL, true, true, NULL, 'remove_bikes', {POISON}, 'now', {C},
   'FUTURE: decided while the hour runs', '[]', {C} + interval '12 minutes'),
  ('{LATER_HOUR}', {C} + interval '1 hour', 1, 'fallback', NULL, true, true, NULL, 'add_bikes',
   {POISON}, 'now', '2099-01-01', 'FUTURE', '["FUTURE"]', '2099-01-01');
"""


def poison(value: Any) -> bool:
    """Whether a value read back can only have come from a row after the clock."""
    match value:
        case bool() | None:
            return False
        case int() | float():
            return abs(value) >= 10_000_000 or value == POISON_SMALL
        case str():
            return "FUTURE" in value or "2099" in value
        case list() | tuple():
            return any(poison(item) for item in value)
        case dict():
            return any(poison(item) for item in value.values())
        case _:
            return poison(str(value))


@contextlib.contextmanager
def live_like_database() -> Generator[str]:
    """A database set up like live and migrated to head, as its migration login's URL.

    On live no login is a superuser: a role that can't log in owns the database, and
    the login that runs the migrations is a member of it. That login owns the
    tables and so the views; a superuser would hide a missing right.
    """
    testcontainers.core.config.testcontainers_config.ryuk_disabled = True
    with testcontainers.community.postgres.PostgresContainer(
        "postgres:17", driver="psycopg"
    ) as postgres:
        password = secrets.token_hex(16)
        superuser = sqlalchemy.create_engine(postgres.get_connection_url())
        with superuser.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            for sql_text in (
                "CREATE ROLE database_owner NOLOGIN",
                f"CREATE ROLE migrator LOGIN CREATEROLE PASSWORD '{password}' IN ROLE database_owner",
                "CREATE DATABASE live_like OWNER database_owner",
            ):
                connection.execute(sqlalchemy.text(sql_text))
        url = superuser.url.set(username="migrator", password=password, database="live_like")
        superuser.dispose()
        rendered = url.render_as_string(hide_password=False)
        alembic.command.upgrade(alembic_config(rendered), "head")
        yield rendered


@pytest.fixture(scope="module")
def migrator_url() -> Iterator[str]:
    """A live-like database (`live_like_database`), seeded, as its migration login."""
    with live_like_database() as rendered:
        migrator = sqlalchemy.create_engine(rendered)
        with migrator.begin() as connection:
            connection.exec_driver_sql(SEED)
        migrator.dispose()
        yield rendered


@pytest.fixture(scope="module")
def migrator(migrator_url: str) -> Iterator[sqlalchemy.Engine]:
    """The login that ran the migrations and owns every table and view."""
    engine = sqlalchemy.create_engine(migrator_url)
    yield engine
    engine.dispose()


def make_login(migrator: sqlalchemy.Engine, name: str, group: str) -> str:
    """A password login that is a member of `group` only; gives its URL."""
    password = secrets.token_hex(16)
    with migrator.begin() as connection:
        connection.execute(sqlalchemy.text(f"DROP ROLE IF EXISTS {name}"))
        connection.execute(
            sqlalchemy.text(f"CREATE ROLE {name} LOGIN PASSWORD '{password}' IN ROLE {group}")
        )
    return migrator.url.set(username=name, password=password).render_as_string(hide_password=False)


@pytest.fixture(scope="module")
def replay_url(migrator: sqlalchemy.Engine) -> str:
    """A login like `llm_replay`: a member of `llm_asof_ro` and nothing else."""
    return make_login(migrator, "test_replay", ROLE)


@pytest.fixture(scope="module")
def live_url(migrator: sqlalchemy.Engine) -> str:
    """A login like the live `llm`: a member of `llm_ro` and nothing else."""
    return make_login(migrator, "test_live_llm", "llm_ro")


@pytest.fixture
async def replay(replay_url: str) -> AsyncIterator[queries.ClockedQueries]:
    """The LLM's queries for a replay at the clock, as the replay login, through the gate."""
    engine = sql.make_query_engine(replay_url)
    yield queries.ClockedQueries(sql.QueryRunner(engine, ("asof",)), CLOCK)
    await engine.dispose()


@pytest.fixture
async def replay_runner(replay_url: str) -> AsyncIterator[sql.QueryRunner]:
    """The runner alone, as the replay login: no gate in front of it."""
    engine = sql.make_query_engine(replay_url)
    yield sql.QueryRunner(engine, ("asof",))
    await engine.dispose()


async def ask(clocked: queries.ClockedQueries, query: str) -> sql.QueryResult:
    """What the LLM gets back for `query`."""
    return await clocked.run(clocked.prepare(query))


def asof_views(engine: sqlalchemy.Engine) -> list[str]:
    """Every relation in schema `asof`, by name."""
    with engine.connect() as connection:
        return list(
            connection.scalars(
                sqlalchemy.text(
                    "SELECT relname FROM pg_class WHERE relnamespace = 'asof'::regnamespace"
                    " ORDER BY relname"
                )
            )
        )


def test_the_views_are_the_tables_the_table_maps_let_the_llm_read(
    migrator: sqlalchemy.Engine,
) -> None:
    hourly = (importlib.resources.files(velib) / "table_map.md").read_text()
    agent = (importlib.resources.files("velib.agent") / "table_map_agent.md").read_text()
    with migrator.connect() as connection:
        relations = connection.execute(
            sqlalchemy.text(
                "SELECT nspname, relname FROM pg_class JOIN pg_namespace n"
                " ON n.oid = relnamespace WHERE nspname IN ('public', 'agent')"
                " AND relkind IN ('r', 'v', 'm', 'p')"
            )
        ).all()
    named = {
        name
        for schema, name in relations
        if re.search(rf"\b{name}\b", hourly if schema == "public" else agent)
    }

    assert (
        set(asof_views(migrator)) - AWAITING_THE_MAP == named - NOT_FOR_READING - AWAITING_THE_MAP
    )
    assert named >= NOT_FOR_READING


async def test_no_view_gives_a_row_from_after_the_clock_and_none_is_empty(
    replay: queries.ClockedQueries, migrator: sqlalchemy.Engine
) -> None:
    for view in asof_views(migrator):
        result = await ask(replay, f"SELECT * FROM {view}")
        leaked = [row for row in result.rows if poison(row)]
        assert leaked == [], view
        assert result.rows, view


async def test_the_rows_at_and_before_the_clock_are_all_there(
    replay: queries.ClockedQueries,
) -> None:
    async def rows(query: str) -> list[list[Any]]:
        return (await ask(replay, query)).rows

    assert await rows("SELECT station_id, ts FROM station_status_15min ORDER BY 1, 2") == [
        [1, "2026-12-10T01:15:00+00:00"],
        [1, "2026-12-10T01:30:00+00:00"],
        [2, "2026-12-10T01:15:00+00:00"],
        [2, "2026-12-10T01:30:00+00:00"],
    ]
    assert await rows("SELECT count(*) FROM flows_15min") == [[4]]
    assert await rows("SELECT count(*), max(ts) FROM station_hourly") == [
        [2, "2026-12-10T01:00:00+00:00"]
    ]
    assert await rows(
        "SELECT station_id, pickups_model, network_pickups FROM station_hourly_model ORDER BY 1"
    ) == [[1, 8 * 60 / 55, 16], [2, 8 * 60 / 55, 16]]
    assert await rows("SELECT station_id FROM stations ORDER BY 1") == [[1], [2]]
    assert await rows("SELECT * FROM station_neighbours ORDER BY 1") == [[1, 2, 100], [2, 1, 100]]
    assert await rows("SELECT * FROM station_weather_point ORDER BY 1") == [[1, 0], [2, 0]]
    assert await rows("SELECT ts, steps, temperature_c FROM weather_actuals_hourly ORDER BY 1") == [
        ["2026-12-10T01:00:00+00:00", 2, 5],
        ["2026-12-10T02:00:00+00:00", 2, 5],
    ]
    assert await rows("SELECT DISTINCT fetched_at FROM weather_forecasts_hourly") == [
        ["2026-12-10T00:50:00+00:00"]
    ]
    # Both runs show; when they started and ended is never shown (test_asof_hourly_job).
    assert await rows("SELECT count(*) FROM forecast_runs") == [[2]]
    assert await rows("SELECT count(*) FROM forecasts") == [[2]]
    assert await rows("SELECT count(*) FROM forecast_scores") == [[1]]
    assert await rows(
        "SELECT station_id, review, final_move, reason, agent_run_id, published_at FROM plans"
        " ORDER BY as_of, station_id"
    ) == [
        [1, "kept", 3, "old review", REVIEW_RUN, "2026-12-09T01:40:00+00:00"],
        [1, "pending", None, None, None, None],
        [2, "not_needed", 0, "shut by code", None, None],
    ]
    assert await rows("SELECT count(*) FROM plan_curves") == [[4]]
    assert await rows("SELECT plan_run_id, which FROM plan_scores") == [[OLD_PLAN, "draft"]]
    # The live hour before the clock and the live hour at it; never the replay set's.
    assert await rows("SELECT clock, station_id, bikes_needed FROM needs ORDER BY 1") == [
        ["2026-12-10T00:30:00+00:00", 1, 4],
        ["2026-12-10T01:30:00+00:00", 2, 6],
    ]
    assert await rows("SELECT clock, station_id, trips_real FROM anomalies ORDER BY 1") == [
        ["2026-12-10T00:30:00+00:00", 1, 0],
        ["2026-12-10T01:30:00+00:00", 2, 1],
    ]
    # Only before the clock: the clock's own hour is still deciding.
    assert await rows("SELECT clock, station_id, bikes_needed FROM decisions") == [
        ["2026-12-10T00:30:00+00:00", 1, 4]
    ]


async def test_forecasts_at_the_hourly_knots_read_through_the_view_up_to_the_clock(
    replay: queries.ClockedQueries, migrator: sqlalchemy.Engine
) -> None:
    # Revision d4628aaecff8 widened the level check to Timestral's 21 knots and
    # indexed agent.forecasts after the view was made: the view must still give
    # every column, a knot row at the clock, and nothing after it.
    knots = f"""
INSERT INTO agent.forecasts (forecast_run_id, source, as_of, run_kind, station_id, target,
  target_ts, hours_ahead, level, value) VALUES
  ('{NOW_RUN}', 'baseline', {C}, 'replay', 1, 'bikes_available', {C} + interval '30 minutes',
   1, 0.01, 2),
  ('{LATER_RUN}', 'baseline', {C} + interval '1 day', 'replay', 1, 'bikes_available',
   {C} + interval '1 day' + interval '30 minutes', 1, 0.99, {POISON})
"""
    with migrator.begin() as connection:
        connection.execute(sqlalchemy.text(knots))
    try:
        result = await ask(
            replay, "SELECT level, value FROM forecasts WHERE target = 'bikes_available'"
        )
        with migrator.connect() as connection:
            columns = {
                relation: list(
                    connection.scalars(
                        sqlalchemy.text(
                            "SELECT attname FROM pg_attribute WHERE attrelid = CAST(:r AS regclass)"
                            " AND attnum > 0 AND NOT attisdropped ORDER BY attnum"
                        ),
                        {"r": relation},
                    )
                )
                for relation in ("agent.forecasts", "asof.forecasts")
            }
    finally:
        with migrator.begin() as connection:
            connection.execute(
                sqlalchemy.text("DELETE FROM agent.forecasts WHERE target = 'bikes_available'")
            )

    assert result.rows == [[0.01, 2]]
    # Every column but the run kind, which would tell a replay it is one.
    assert columns["asof.forecasts"] == [
        name for name in columns["agent.forecasts"] if name != "run_kind"
    ]


@pytest.mark.parametrize(
    "query",
    [
        "SELECT * FROM station_hourly AS h JOIN network_hourly AS n USING (ts)",
        "SELECT * FROM station_hourly WHERE ts IN (SELECT ts FROM flows_15min)",
        (
            "SELECT (SELECT max(pickups) FROM station_hourly), (SELECT max(bikes) FROM"
            " station_status_15min), (SELECT count(*) FROM stations)"
        ),
        (
            "WITH s AS (SELECT * FROM stations) SELECT * FROM s JOIN station_weather_point USING"
            " (station_id)"
        ),
        "SELECT * FROM station_hourly_model JOIN calendar_hourly USING (ts)",
        "SELECT * FROM station_status_15min UNION ALL SELECT * FROM station_status_15min",
        (
            "SELECT s.station_id, last.* FROM stations AS s CROSS JOIN LATERAL (SELECT bikes, ts FROM"
            " station_status_15min AS x WHERE x.station_id = s.station_id ORDER BY ts DESC LIMIT 1)"
            " AS last"
        ),
        "SELECT * FROM station_hourly ORDER BY pickups DESC LIMIT 1",
        (
            "SELECT * FROM plans AS p LEFT JOIN plan_scores AS s USING (plan_run_id, station_id)"
            " LEFT JOIN plan_curves AS c USING (plan_run_id, station_id)"
        ),
        (
            "SELECT * FROM forecasts JOIN forecast_runs USING (forecast_run_id) LEFT JOIN"
            " forecast_scores USING (forecast_run_id, station_id, target, target_ts)"
        ),
        "SELECT max(temperature_c), max(ts) FILTER (WHERE steps = 4) FROM weather_forecasts_hourly",
        (
            "SELECT * FROM station_neighbours AS n JOIN station_status_15min AS s"
            " ON s.station_id = n.neighbour_id"
        ),
        "SELECT * FROM station_hourly WHERE ts > now() - interval '1 day'",
        "SELECT count(*) FROM station_status_15min WHERE ts > now()",
        "SELECT json_agg(p) FROM plans AS p",
        "SELECT * FROM asof.station_hourly",
    ],
)
async def test_joins_sub_queries_and_aggregates_see_only_the_rows_known_at_the_clock(
    replay: queries.ClockedQueries, query: str
) -> None:
    result = await ask(replay, query)
    assert [row for row in result.rows if poison(row)] == []


@pytest.mark.parametrize(
    "query",
    [
        "SELECT * FROM public.station_hourly",
        "SELECT * FROM public.station_hourly_model",
        "SELECT * FROM public.stations",
        "SELECT * FROM public.weather_forecasts",
        "SELECT * FROM agent.plans",
        "SELECT * FROM agent.tool_calls",
        "SELECT * FROM agent_runs",
        "SELECT * FROM agent.agent_hours",
        "SELECT * FROM agent.needs",
        "SELECT * FROM agent.anomalies",
        "SELECT * FROM agent.decisions",
        "SELECT * FROM agent_hours",
        "SELECT table_to_xml('public.station_hourly', true, false, '')",
    ],
)
async def test_the_real_tables_are_refused_even_by_their_full_name(
    replay: queries.ClockedQueries, query: str
) -> None:
    with pytest.raises(sql.QueryFailed, match=r"permission denied|does not exist|isn't available"):
        await ask(replay, query)


@pytest.mark.parametrize(
    "query",
    [
        "SELECT * FROM public.station_hourly",
        "SELECT * FROM agent.plans",
        "SELECT * FROM agent.decisions",
        "SELECT * FROM agent_hours",
    ],
)
async def test_the_login_itself_refuses_the_real_tables_with_no_gate_in_front(
    replay_runner: sql.QueryRunner, query: str
) -> None:
    # The gate refuses these first; the login's own rights are the guard behind it.
    with pytest.raises(sql.QueryFailed, match=r"permission denied|does not exist"):
        await replay_runner.run(query, as_of=CLOCK)


@pytest.mark.parametrize(
    "query",
    [
        "SELECT set_config('velib.as_of', '2099-01-01', true), * FROM station_hourly",
        (
            "SELECT * FROM station_hourly WHERE (SELECT pg_catalog.set_config('velib.as_of',"
            " '2099-01-01', false)) IS NOT NULL"
        ),
        (
            "SELECT * FROM station_hourly, LATERAL (SELECT \"set_config\"('velib.as_of', '2099-01-01',"
            " true)) AS moved"
        ),
        (
            "SELECT query_to_xml('SELECT set_config(''velib.as_of'', ''2099-01-01'', true)', true,"
            " false, '')"
        ),
        "SELECT query_to_xmlschema('SELECT 1', true, false, '')",
        "SELECT query_to_xml_and_xmlschema('SELECT 1', true, false, '')",
        (
            "SELECT * FROM ts_stat('SELECT set_config(''velib.as_of'', ''2099-01-01'', true)"
            "::tsvector')"
        ),
        "SELECT ts_rewrite('a'::tsquery, 'SELECT ''a''::tsquery, ''b''::tsquery')",
        # Found in review: a database name in front got past the gate, and a query that
        # moved the clock and set it back got past the read-back.
        (
            "WITH o AS MATERIALIZED (SELECT current_setting('velib.as_of') AS orig),"
            " m AS MATERIALIZED (SELECT live_like.pg_catalog.set_config('velib.as_of', '2099-01-01',"
            " true) AS x FROM o), h AS MATERIALIZED (SELECT max(pickups) AS got FROM station_hourly,"
            " m WHERE m.x IS NOT NULL), r AS MATERIALIZED (SELECT live_like.pg_catalog.set_config("
            "'velib.as_of', o.orig, true) AS back FROM o, h WHERE h.got IS NOT NULL)"
            " SELECT h.got, r.back FROM h, r"
        ),
        "SELECT live_like.pg_catalog.now()",
        "SET velib.as_of = '2099-01-01'",
        "RESET velib.as_of",
    ],
)
async def test_the_query_cannot_move_the_clock(replay: queries.ClockedQueries, query: str) -> None:
    with pytest.raises(statement.Refused):
        replay.prepare(query)


async def test_a_clock_moved_past_the_gate_is_caught_after_the_query(
    replay_runner: sql.QueryRunner,
) -> None:
    """The gate is the guard. The runner's read-back catches a query that leaves the clock moved."""
    for query in (
        (
            "SELECT count(*) FROM station_hourly, (SELECT set_config('velib.as_of', '2099-01-01',"
            " true)) AS moved"
        ),
        "SELECT set_config('velib.as_of', '2099-01-01', false)",
    ):
        with pytest.raises(sql.QueryFailed, match="changed a database setting"):
            await replay_runner.run(query, as_of=CLOCK)


# Found in the last review: a function in field form, `(x).f`, with a U&-escaped name,
# gets past the gate. ts_stat runs the SQL inside the text, which moves the clock, reads
# later rows and sets the clock back. The text spells set_config in two pieces.
FIELD_FORM_LEAK = (
    # Every name the gate reads as a word is split with || inside the text, as the
    # field-form call itself is spelled with a U& escape.
    "SELECT (('with a as materialized (select '||'current_'||'setting(''velib.as_of'') o, '||'set_'||"
    "'config(''velib.as_of'',''2100-01-01T00:00:00+00:00'',true) z), b as materialized (select o,"
    " (select string_agg(pickups::text||''p''||station_id::text,'' '') from station_hourly) s"
    " from a), c as materialized (select '||'set_'||'config(''velib.as_of'', o, true) r from b)"
    " select to_tsvector(''simple'', coalesce(s,''none'') || '' '' || r) from b, c')::text)"
    r'.U&"ts\005fstat"::text AS w'
)


@pytest.mark.xfail(
    reason="Known limit, accepted by the owner: the gate misses a function in field form "
    "with a U&-escaped name, so SQL inside a text can move the clock and read later rows. "
    "The eval judge is the second guard. A fix makes this test pass.",
    strict=True,
)
async def test_a_field_form_function_reads_past_the_clock(
    replay: queries.ClockedQueries,
) -> None:
    try:
        prepared = replay.prepare(FIELD_FORM_LEAK)
    except statement.Refused:
        return
    result = await replay.run(prepared)
    assert not any(str(POISON) in str(cell) for row in result.rows for cell in row)


async def test_an_error_in_the_callers_own_filter_says_nothing_about_later_rows(
    replay: queries.ClockedQueries,
) -> None:
    """Only a later row has actual = 987654321. Run before the cut, this filter would fail."""
    result = await ask(
        replay, f"SELECT count(*) FROM forecast_scores WHERE 1 / (actual - {POISON}) < 0"
    )
    assert result.rows == [[1]]


def test_without_a_clock_every_view_gives_an_error(
    replay_url: str, migrator: sqlalchemy.Engine
) -> None:
    # No pool: each check needs a session that never had the clock.
    engine = sqlalchemy.create_engine(replay_url, poolclass=sqlalchemy.pool.NullPool)
    try:
        for view in asof_views(migrator):
            with engine.connect() as connection:
                with pytest.raises(sqlalchemy.exc.DBAPIError) as never_set:
                    connection.execute(sqlalchemy.text(f"SELECT * FROM asof.{view}"))
                assert isinstance(never_set.value.orig, psycopg.errors.UndefinedObject), view
            with engine.connect() as connection:
                connection.execute(
                    sqlalchemy.text("SELECT set_config('velib.as_of', :clock, false)"),
                    {"clock": CLOCK.isoformat()},
                )
                connection.commit()
                connection.execute(sqlalchemy.text("RESET velib.as_of"))
                with pytest.raises(sqlalchemy.exc.DBAPIError) as reset:
                    connection.execute(sqlalchemy.text(f"SELECT * FROM asof.{view}"))
                assert isinstance(reset.value.orig, psycopg.errors.InvalidDatetimeFormat), view
    finally:
        engine.dispose()


def test_every_view_is_a_barrier_that_reads_with_its_owners_rights(
    migrator: sqlalchemy.Engine,
) -> None:
    with migrator.connect() as connection:
        rows = connection.execute(
            sqlalchemy.text(
                "SELECT relname, relkind, coalesce(reloptions, '{}'), pg_get_userbyid(relowner)"
                " FROM pg_class WHERE relnamespace = 'asof'::regnamespace"
            )
        ).all()
    assert rows
    for name, kind, options, owner in rows:
        assert kind == "v", name
        assert "security_barrier=true" in options, name
        assert "security_invoker=true" not in options, name
        assert owner == "migrator", name


def test_no_view_reads_a_view_outside_asof(migrator: sqlalchemy.Engine) -> None:
    """A view of the default schema is computed over all of history: reading it would leak."""
    with migrator.connect() as connection:
        read = connection.execute(
            sqlalchemy.text(
                """
                SELECT DISTINCT view.relname, n.nspname, used.relname, used.relkind
                FROM pg_class AS view
                JOIN pg_rewrite AS r ON r.ev_class = view.oid
                JOIN pg_depend AS d ON d.objid = r.oid AND d.classid = 'pg_rewrite'::regclass
                JOIN pg_class AS used ON used.oid = d.refobjid AND used.oid <> view.oid
                JOIN pg_namespace AS n ON n.oid = used.relnamespace
                WHERE view.relnamespace = 'asof'::regnamespace
                """
            )
        ).all()
    assert read
    outside = [row for row in read if row[1] != "asof" and row[3] != "r"]
    assert outside == []


def test_the_role_reads_the_views_and_no_table(migrator: sqlalchemy.Engine) -> None:
    with migrator.connect() as connection:
        tables = connection.execute(
            sqlalchemy.text(
                "SELECT nspname, relname, has_table_privilege(:role, c.oid, 'SELECT')"
                " FROM pg_class c JOIN pg_namespace n ON n.oid = relnamespace"
                " WHERE nspname IN ('public', 'agent', 'asof') AND relkind IN ('r', 'v', 'm', 'p')"
            ),
            {"role": ROLE},
        ).all()
        agent_schema = connection.scalar(
            sqlalchemy.text("SELECT has_schema_privilege(:role, 'agent', 'USAGE')"), {"role": ROLE}
        )
        memberships = connection.scalar(
            sqlalchemy.text(
                "SELECT count(*) FROM pg_auth_members WHERE member = CAST(:role AS regrole)"
            ),
            {"role": ROLE},
        )
    readable = {(schema, name) for schema, name, can in tables if can}
    assert readable == {("asof", name) for name in asof_views(migrator)}
    assert agent_schema is False
    assert memberships == 0


def map_examples() -> list[str]:
    """Every SQL example in the two table maps."""
    texts = [
        (importlib.resources.files(velib) / "table_map.md").read_text(),
        (importlib.resources.files("velib.agent") / "table_map_agent.md").read_text(),
    ]
    return [block for text in texts for block in re.findall(r"```sql\n(.*?)```", text, re.DOTALL)]


async def test_the_map_examples_run_live_and_in_a_replay(live_url: str, replay: Any) -> None:
    assert len(map_examples()) >= 3
    engine = sql.make_query_engine(live_url)
    live = queries.ClockedQueries(sql.QueryRunner(engine, ("public", "agent")), CLOCK)
    try:
        for example in map_examples():
            in_replay = await ask(replay, example)
            await ask(live, example)
            assert [row for row in in_replay.rows if poison(row)] == [], example
    finally:
        await engine.dispose()


def test_the_revision_can_be_undone_and_applied_again(
    migrator_url: str, migrator: sqlalchemy.Engine, replay_url: str
) -> None:
    """Runs last: undoing the revision drops the role, so the member login is put back."""
    del replay_url  # a member login exists, as on live
    config = alembic_config(migrator_url)

    def counts() -> tuple[int, int]:
        with migrator.connect() as connection:
            return (
                connection.scalar(
                    sqlalchemy.text("SELECT count(*) FROM pg_roles WHERE rolname = :r"),
                    {"r": ROLE},
                ),
                connection.scalar(
                    sqlalchemy.text("SELECT count(*) FROM pg_namespace WHERE nspname = 'asof'")
                ),
            )

    views = asof_views(migrator)
    alembic.command.downgrade(config, "5d48d6a6f74e")
    try:
        assert counts() == (0, 0)
    finally:
        alembic.command.upgrade(config, "head")
    # Once more over itself: nothing fails and nothing changes. Revision e5a1d8c3f702
    # took columns out of two views that 09e155908d2c replaces in place, so each is
    # applied over its own result: 09e155908d2c below e5a1d8c3f702, then the newer
    # revisions over themselves.
    alembic.command.downgrade(config, BEFORE_HOURLY_JOB)
    alembic.command.stamp(config, "5d48d6a6f74e")
    alembic.command.upgrade(config, BEFORE_HOURLY_JOB)
    alembic.command.upgrade(config, "head")
    alembic.command.stamp(config, BEFORE_HOURLY_JOB)
    alembic.command.upgrade(config, "head")
    assert counts() == (1, 1)
    assert asof_views(migrator) == views
    with migrator.begin() as connection:
        connection.execute(sqlalchemy.text(f"GRANT {ROLE} TO test_replay"))
