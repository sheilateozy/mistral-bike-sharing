"""Revision 4e7b65011bee removes what only the nightly design used, and puts it back on the way down.

The nightly design's tables, views, roles, columns and rows go; the hourly job's
stay. Going back to c71e4d9a2b58 must give the very schema that revision made, so
the older revisions' own downgrades still find what they drop.
"""

import contextlib
import uuid
from collections.abc import Generator, Iterator
from typing import Any

import alembic.command
import psycopg.errors
import pytest
import sqlalchemy
import sqlalchemy.exc

from tests.conftest import alembic_config

# ruff: noqa: S608 - every statement here is built from names and values in this file

REMOVAL = "4e7b65011bee"
BEFORE_REMOVAL = "c71e4d9a2b58"
NIGHTLY_ROLES = ("llm_ro", "llm_asof_ro")
GONE = (
    "agent.plans",
    "agent.plan_curves",
    "agent.plan_scores",
    "agent.forecast_scores",
    "public.station_facts",
    "asof.plans",
    "asof.plan_curves",
    "asof.plan_scores",
    "asof.forecast_scores",
)
GONE_COLUMNS = ("plan_run_id", "decision", "move", "reason")
SCHEMAS = "('public', 'agent', 'asof')"

HOURLY_RUN = uuid.UUID(int=1)
NIGHTLY_RUN = uuid.UUID(int=2)
BASELINE_RUN = uuid.UUID(int=3)
PLAN_RUN = uuid.UUID(int=4)
REVIEW_RUN = uuid.UUID(int=5)
STATION_RUN = uuid.UUID(int=6)
HOUR = uuid.UUID(int=7)
TRIAGE_RUN = uuid.UUID(int=8)
STATION = 213688169
# Everything the removal deletes or keeps, as the database held it before: one row of
# each nightly kind, and the hourly job's own rows beside them.
SEED = f"""
INSERT INTO agent.forecast_runs (forecast_run_id, source, model, settings, as_of, run_kind,
  label, started_at, finished_at, status) VALUES
  ('{HOURLY_RUN}', 'timestral', 'm', '{{}}', '2026-12-12 14:00+00', 'live', NULL,
   '2026-12-12 14:01+00', '2026-12-12 14:02+00', 'ok'),
  ('{NIGHTLY_RUN}', 'timestral', 'm', '{{}}', '2026-12-11 23:30+00', 'live', NULL,
   '2026-12-11 23:31+00', '2026-12-11 23:40+00', 'ok'),
  ('{BASELINE_RUN}', 'baseline', 'b', '{{}}', '2026-12-12 14:00+00', 'replay', 'set1',
   '2026-12-14 09:00+00', '2026-12-14 09:01+00', 'ok');
INSERT INTO agent.forecasts (forecast_run_id, source, as_of, run_kind, station_id, target,
  target_ts, hours_ahead, level, value)
SELECT forecast_run_id, source, as_of, run_kind, {STATION}, 'pickups',
       date_trunc('hour', as_of) + interval '1 hour', 1, 0.50, 3
FROM agent.forecast_runs;
INSERT INTO agent.forecast_scores (forecast_run_id, source, as_of, run_kind, station_id, target,
  target_ts, hours_ahead, actual, middle, error)
SELECT forecast_run_id, source, as_of, run_kind, station_id, target, target_ts, hours_ahead,
       2, value, value - 2
FROM agent.forecasts WHERE forecast_run_id <> '{HOURLY_RUN}';
INSERT INTO agent.plans (plan_run_id, station_id, run_kind, as_of, plan_date, forecast_run_id,
  station_state, draft_move, draft_rule, review) VALUES
  ('{PLAN_RUN}', {STATION}, 'live', '2026-12-11 23:30+00', '2026-12-12', '{NIGHTLY_RUN}', 'open',
   3, 'move', 'kept');
INSERT INTO agent.plan_curves (plan_run_id, station_id, start_count, turned_away, no_bike,
  no_dock) VALUES ('{PLAN_RUN}', {STATION}, 0, 3, 3, 0);
INSERT INTO agent.plan_scores (plan_run_id, station_id, plan_date, which, start_count,
  turned_away, no_bike, no_dock) VALUES ('{PLAN_RUN}', {STATION}, '2026-12-12', 'draft', 8, 1, 1, 0);
INSERT INTO agent.agent_runs (agent_run_id, plan_run_id, station_id, run_kind, model,
  prompt_version, started_at, turns, status, decision, move, reason, messages, task, clock) VALUES
  ('{REVIEW_RUN}', '{PLAN_RUN}', {STATION}, 'live', 'm', 'p', '2026-12-11 23:45+00', 2, 'ok',
   'keep', 3, 'plan review', '[]', 'plan_review', NULL),
  ('{TRIAGE_RUN}', NULL, {STATION}, 'live', 'm', 'p', '2026-12-12 14:05+00', 1, 'ok',
   NULL, NULL, NULL, '[]', 'anomaly_triage', '2026-12-12 14:00+00'),
  ('{STATION_RUN}', NULL, {STATION}, 'live', 'm', 'p', '2026-12-12 14:03+00', 3, 'ok',
   'change', 4, 'station run', '[]', 'station', '2026-12-12 14:00+00');
INSERT INTO agent.tool_calls (agent_run_id, seq, tool, arguments, ok)
SELECT agent_run_id, 1, 'query_data', '{{}}', true FROM agent.agent_runs;
INSERT INTO agent.agent_hours (hour_id, clock, run_kind, status, forecast_run_id, started_at)
VALUES ('{HOUR}', '2026-12-12 14:00+00', 'live', 'ok', '{HOURLY_RUN}', '2026-12-12 14:01+00');
INSERT INTO agent.decisions (hour_id, clock, station_id, source, agent_run_id, on_need_list,
  anomaly_fired, decision, direction, bikes_needed, by_when, deadline_ts, reason, reports,
  saved_at) VALUES
  ('{HOUR}', '2026-12-12 14:00+00', {STATION}, 'agent', '{STATION_RUN}', true, false, 'change',
   'add_bikes', 4, 'now', '2026-12-12 14:00+00', 'station run', '[]', '2026-12-12 14:04+00');
INSERT INTO public.station_facts (station_id, area_code, area_name)
VALUES ({STATION}, '75101', 'Paris 1er');
"""
AGENT_TABLES = (
    "agent.decisions",
    "agent.needs",
    "agent.anomalies",
    "agent.agent_hours",
    "agent.tool_calls",
    "agent.agent_runs",
    "agent.forecasts",
    "agent.forecast_runs",
)

# Everything in the three schemas a downgrade must make again exactly: each a list of rows.
SNAPSHOT = {
    "columns": f"""
        SELECT table_schema, table_name, column_name, data_type, is_nullable, column_default
        FROM information_schema.columns WHERE table_schema IN {SCHEMAS}""",
    "constraints": f"""
        SELECT n.nspname, t.relname, c.conname, pg_get_constraintdef(c.oid)
        FROM pg_constraint c JOIN pg_class t ON t.oid = c.conrelid
        JOIN pg_namespace n ON n.oid = t.relnamespace WHERE n.nspname IN {SCHEMAS}""",
    "indexes": f"""
        SELECT schemaname, tablename, indexname, indexdef FROM pg_indexes
        WHERE schemaname IN {SCHEMAS}""",
    "views": f"""
        SELECT n.nspname, c.relname, pg_get_viewdef(c.oid, true), c.reloptions::text
        FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE c.relkind = 'v' AND n.nspname IN {SCHEMAS}""",
    "privileges": f"""
        SELECT n.nspname, c.relname, a.grantee::regrole::text, a.privilege_type,
               a.grantor::regrole::text, a.is_grantable
        FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace,
             aclexplode(c.relacl) AS a
        -- An owner's own rights show only once some grant has filled in the list,
        -- which other tests may do: they say nothing about this revision.
        WHERE n.nspname IN {SCHEMAS} AND a.grantee <> c.relowner""",
    "schema privileges": f"""
        SELECT n.nspname, a.grantee::regrole::text, a.privilege_type
        FROM pg_namespace n, aclexplode(n.nspacl) AS a WHERE n.nspname IN {SCHEMAS}""",
    "default privileges": """
        SELECT d.defaclrole::regrole::text, d.defaclnamespace::regnamespace::text,
               d.defaclobjtype, a.grantee::regrole::text, a.privilege_type
        FROM pg_default_acl d, aclexplode(d.defaclacl) AS a""",
    "comments": f"""
        SELECT n.nspname, c.relname, obj_description(c.oid, 'pg_class')
        FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname IN {SCHEMAS} AND obj_description(c.oid, 'pg_class') IS NOT NULL""",
}

type Snapshot = dict[str, list[tuple[str, ...]]]


def snapshot(url: str) -> Snapshot:
    """The schema of the database at `url`, as sorted rows of text, one list per kind."""
    engine = sqlalchemy.create_engine(url)
    try:
        with engine.connect() as connection:
            return {
                kind: sorted(
                    tuple(str(value) for value in row)
                    for row in connection.execute(sqlalchemy.text(query))
                )
                for kind, query in SNAPSHOT.items()
            }
    finally:
        engine.dispose()


def differences(found: Snapshot, expected: Snapshot) -> dict[str, dict[str, list[tuple[str, ...]]]]:
    """Per kind, the rows only `found` has and those only `expected` has; empty if equal."""
    return {
        kind: {
            "only found": sorted(set(found[kind]) - set(expected[kind])),
            "only expected": sorted(set(expected[kind]) - set(found[kind])),
        }
        for kind in SNAPSHOT
        if found[kind] != expected[kind]
    }


def scalars(url: str, query: str) -> list[Any]:
    """The first column of every row `query` gives on the database at `url`."""
    engine = sqlalchemy.create_engine(url)
    try:
        with engine.connect() as connection:
            return list(connection.scalars(sqlalchemy.text(query)))
    finally:
        engine.dispose()


def run(url: str, statements: str) -> None:
    """Run `statements` in one transaction on the database at `url`."""
    engine = sqlalchemy.create_engine(url)
    try:
        with engine.begin() as connection:
            connection.exec_driver_sql(statements)
    finally:
        engine.dispose()


def roles_left() -> str:
    """A query for which of the two nightly roles still exist."""
    return f"SELECT rolname FROM pg_roles WHERE rolname IN {NIGHTLY_ROLES!r} ORDER BY 1"


@contextlib.contextmanager
def second_database(database_url: str, name: str) -> Generator[str]:
    """A new empty database on the same server, as a URL; dropped at the end."""
    admin = sqlalchemy.create_engine(database_url, isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.execute(sqlalchemy.text(f"DROP DATABASE IF EXISTS {name}"))
        connection.execute(sqlalchemy.text(f"CREATE DATABASE {name}"))
    try:
        yield (
            sqlalchemy.make_url(database_url)
            .set(database=name)
            .render_as_string(hide_password=False)
        )
    finally:
        with admin.connect() as connection:
            connection.execute(sqlalchemy.text(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)"))
        admin.dispose()


def test_at_head_the_nightly_tables_views_and_roles_are_gone(database_url: str) -> None:
    found = scalars(
        database_url,
        "SELECT name FROM unnest(ARRAY["
        + ", ".join(f"'{name}'" for name in GONE)
        + "]) AS name WHERE to_regclass(name) IS NOT NULL",
    )

    assert found == []
    assert scalars(database_url, roles_left()) == []


def test_at_head_no_role_but_the_agent_s_gets_tables_of_schema_agent_made_later(
    database_url: str,
) -> None:
    grantees = scalars(
        database_url,
        "SELECT DISTINCT a.grantee::regrole::text FROM pg_default_acl d,"
        " aclexplode(d.defaclacl) AS a WHERE d.defaclnamespace = 'agent'::regnamespace",
    )

    assert grantees == ["agent_rw"]


def test_at_head_agent_runs_has_no_nightly_column_and_no_task_default(database_url: str) -> None:
    columns = scalars(
        database_url,
        "SELECT column_name FROM information_schema.columns"
        " WHERE table_schema = 'agent' AND table_name = 'agent_runs'",
    )
    task_default = scalars(
        database_url,
        "SELECT column_default FROM information_schema.columns"
        " WHERE table_schema = 'agent' AND table_name = 'agent_runs' AND column_name = 'task'",
    )

    assert set(GONE_COLUMNS) & set(columns) == set()
    assert task_default == [None]


@pytest.mark.parametrize(
    "statement",
    [
        (
            "INSERT INTO agent.agent_runs (agent_run_id, station_id, run_kind, model,"
            " prompt_version, started_at, turns, status, messages, task) VALUES"
            " (gen_random_uuid(), 1, 'live', 'm', 'p', now(), 1, 'ok', '[]', 'plan_review')"
        ),
        (
            "INSERT INTO agent.agent_runs (agent_run_id, station_id, run_kind, model,"
            " prompt_version, started_at, turns, status, messages, task) VALUES"
            " (gen_random_uuid(), 1, 'live', 'm', 'p', now(), 1, 'ok', '[]', 'anomaly_triage')"
        ),
        (
            "INSERT INTO agent.forecast_runs (forecast_run_id, source, model, settings, as_of,"
            " run_kind, started_at, status) VALUES (gen_random_uuid(), 'baseline', 'b', '{}',"
            " now(), 'live', now(), 'ok')"
        ),
    ],
)
def test_at_head_a_nightly_task_or_the_baseline_source_is_refused(
    database_url: str, statement: str
) -> None:
    with pytest.raises(sqlalchemy.exc.IntegrityError) as refused:
        run(database_url, statement)
    assert isinstance(refused.value.orig, psycopg.errors.CheckViolation)


def test_at_head_a_forecast_row_of_the_baseline_source_is_refused(database_url: str) -> None:
    run_id = uuid.uuid4()
    statement = f"""
        INSERT INTO agent.forecast_runs (forecast_run_id, source, model, settings, as_of, run_kind,
          started_at, status) VALUES ('{run_id}', 'timestral', 'm', '{{}}', now(), 'live', now(),
          'ok');
        INSERT INTO agent.forecasts (forecast_run_id, source, as_of, run_kind, station_id, target,
          target_ts, hours_ahead, level, value) VALUES ('{run_id}', 'baseline', now(), 'live', 1,
          'pickups', now(), 1, 0.50, 1)"""

    with pytest.raises(sqlalchemy.exc.IntegrityError) as refused:
        run(database_url, statement)
    assert isinstance(refused.value.orig, psycopg.errors.CheckViolation)


@pytest.fixture
def before_removal(database_url: str) -> Iterator[str]:
    """The test database taken back to c71e4d9a2b58, empty; at head again afterwards."""
    config = alembic_config(database_url)
    run(database_url, f"TRUNCATE {', '.join(AGENT_TABLES)} CASCADE")
    alembic.command.downgrade(config, BEFORE_REMOVAL)
    try:
        yield database_url
    finally:
        with contextlib.suppress(sqlalchemy.exc.ProgrammingError):
            run(database_url, "TRUNCATE agent.plans, public.station_facts CASCADE")
        alembic.command.upgrade(config, "head")
        run(database_url, f"TRUNCATE {', '.join(AGENT_TABLES)} CASCADE")


def test_the_upgrade_deletes_the_nightly_rows_and_keeps_the_hourly_job_s(
    before_removal: str,
) -> None:
    run(before_removal, SEED)

    alembic.command.upgrade(alembic_config(before_removal), REMOVAL)

    def ids(query: str) -> list[str]:
        return [str(value) for value in scalars(before_removal, query)]

    assert ids("SELECT forecast_run_id FROM agent.forecast_runs") == [str(HOURLY_RUN)]
    assert ids("SELECT DISTINCT forecast_run_id FROM agent.forecasts") == [str(HOURLY_RUN)]
    assert ids("SELECT agent_run_id FROM agent.agent_runs") == [str(STATION_RUN)]
    assert ids("SELECT agent_run_id FROM agent.tool_calls") == [str(STATION_RUN)]
    assert ids("SELECT agent_run_id FROM agent.decisions") == [str(STATION_RUN)]
    assert ids("SELECT hour_id FROM agent.agent_hours") == [str(HOUR)]
    assert ids("SELECT task FROM agent.agent_runs") == ["station"]


def test_the_upgrade_runs_again_over_itself(before_removal: str) -> None:
    config = alembic_config(before_removal)
    alembic.command.upgrade(config, REMOVAL)
    done = snapshot(before_removal)

    alembic.command.stamp(config, BEFORE_REMOVAL)
    alembic.command.upgrade(config, REMOVAL)

    assert snapshot(before_removal) == done


def test_going_back_gives_the_schema_c71e4d9a2b58_made_and_the_roles_go_with_the_last_database(
    database_url: str,
) -> None:
    config = alembic_config(database_url)
    run(database_url, f"TRUNCATE {', '.join(AGENT_TABLES)} CASCADE")
    with second_database(database_url, "made_at_c71e") as fresh_url:
        fresh = alembic_config(fresh_url)
        alembic.command.upgrade(fresh, BEFORE_REMOVAL)
        made = snapshot(fresh_url)

        alembic.command.downgrade(config, BEFORE_REMOVAL)
        try:
            assert differences(snapshot(database_url), made) == {}
            # Once more over itself: going back again changes nothing.
            alembic.command.stamp(config, REMOVAL)
            alembic.command.downgrade(config, BEFORE_REMOVAL)
            assert differences(snapshot(database_url), made) == {}
        finally:
            alembic.command.upgrade(config, "head")

        # The other database still grants both roles, so they stay, with nothing here.
        assert scalars(database_url, roles_left()) == sorted(NIGHTLY_ROLES)
        assert scalars(
            database_url,
            "SELECT count(*) FROM pg_class c, aclexplode(c.relacl) AS a"
            f" WHERE a.grantee::regrole::text IN {NIGHTLY_ROLES!r}",
        ) == [0]

        alembic.command.upgrade(fresh, "head")
        assert scalars(database_url, roles_left()) == []
