"""The two extra database roles: what a login in `agent_rw` or `llm_ro` can and cannot do."""

import pathlib
import re
import secrets
from collections.abc import Iterator

import alembic.command
import alembic.config
import psycopg.errors
import pytest
import sqlalchemy
import sqlalchemy.exc
import testcontainers.community.postgres

import velib
from tests.conftest import alembic_config

BEFORE_ROLES = "3ef84ff0b581"
BEFORE_HOURLY_JOB = "d4628aaecff8"
# What the LLM's login may read in the default schema: the table map's tables and views.
LLM_READS = (
    "station_hourly",
    "station_hourly_model",
    "network_hourly",
    "station_neighbours_hourly",
    "calendar_hourly",
    "weather_actuals_hourly",
    "weather_forecasts_hourly",
    "station_weather_point",
    "stations",
    "flows_15min",
    "station_status_15min",
    "station_neighbours",
)
# Collected tables the table map never names: the LLM's login must not read them.
LLM_HIDDEN = (
    "fetch_log",
    "backfill_log",
    "weather_forecasts",
    "weather_actuals",
    "weather_model_runs",
    "alembic_version",
)
AGENT_TABLES = (
    "forecast_runs",
    "forecasts",
    "forecast_scores",
    "plans",
    "plan_curves",
    "plan_scores",
    "agent_runs",
    "tool_calls",
)
DENIED = psycopg.errors.InsufficientPrivilege


# ruff: noqa: S608 - every statement here is built from the fixed names above


def run(engine: sqlalchemy.Engine, statement: str) -> None:
    """Run one statement in its own transaction, then roll it back, so nothing stays."""
    with engine.connect() as connection:
        connection.execute(sqlalchemy.text(statement))
        connection.rollback()


def refused(engine: sqlalchemy.Engine, statement: str) -> bool:
    """Whether the database refuses the statement for lack of a privilege."""
    try:
        run(engine, statement)
    except sqlalchemy.exc.ProgrammingError as error:
        if isinstance(error.orig, DENIED):
            return True
        raise
    return False


@pytest.fixture
def owner(database_url: str) -> Iterator[sqlalchemy.Engine]:
    """The login that ran the migrations and owns every table."""
    engine = sqlalchemy.create_engine(database_url)
    yield engine
    engine.dispose()


def login(owner: sqlalchemy.Engine, name: str, group: str) -> Iterator[sqlalchemy.Engine]:
    """A fresh password login that is a member of `group` only, dropped again afterwards."""
    password = secrets.token_hex(16)
    with owner.begin() as connection:
        connection.execute(sqlalchemy.text(f"DROP ROLE IF EXISTS {name}"))
        connection.execute(
            sqlalchemy.text(f"CREATE ROLE {name} LOGIN PASSWORD '{password}' IN ROLE {group}")
        )
    engine = sqlalchemy.create_engine(owner.url.set(username=name, password=password))
    try:
        yield engine
    finally:
        engine.dispose()
        with owner.begin() as connection:
            connection.execute(sqlalchemy.text(f"DROP ROLE {name}"))


@pytest.fixture
def agent(owner: sqlalchemy.Engine) -> Iterator[sqlalchemy.Engine]:
    """A login in `agent_rw`, like the agent's own."""
    yield from login(owner, "test_agent_login", "agent_rw")


@pytest.fixture
def llm(owner: sqlalchemy.Engine) -> Iterator[sqlalchemy.Engine]:
    """A login in `llm_ro`, like the one the LLM's SQL runs as."""
    yield from login(owner, "test_llm_login", "llm_ro")


def test_the_llm_login_reads_the_table_map_and_the_agent_tables_and_nothing_else(
    llm: sqlalchemy.Engine,
) -> None:
    for name in LLM_READS:
        run(llm, f"SELECT * FROM {name} LIMIT 1")
    for name in AGENT_TABLES:
        run(llm, f"SELECT * FROM agent.{name} LIMIT 1")
    for name in LLM_HIDDEN:
        assert refused(llm, f"SELECT * FROM {name} LIMIT 1"), name


def test_the_llm_login_reads_exactly_the_tables_the_table_map_names(
    owner: sqlalchemy.Engine,
) -> None:
    table_map = (pathlib.Path(velib.__file__).parent / "table_map.md").read_text()
    with owner.connect() as connection:
        rows = connection.execute(
            sqlalchemy.text(
                "SELECT relname, has_table_privilege('llm_ro', oid, 'SELECT') FROM pg_class"
                " WHERE relnamespace = 'public'::regnamespace"
                " AND relkind IN ('r', 'v', 'm', 'p')"
            )
        ).all()
    readable = {row[0]: row[1] for row in rows}
    named = {name for name in readable if re.search(rf"\b{name}\b", table_map)}

    assert named == set(LLM_READS)
    assert {name for name, can_read in readable.items() if can_read} == named


def test_the_llm_login_can_write_nothing_and_create_nothing(llm: sqlalchemy.Engine) -> None:
    for statement in (
        "INSERT INTO stations (station_id) VALUES (1)",
        "UPDATE stations SET name = 'x'",
        "DELETE FROM stations",
        "TRUNCATE stations",
        "INSERT INTO agent.forecast_runs (forecast_run_id) VALUES (gen_random_uuid())",
        "DELETE FROM agent.forecast_runs",
        "CREATE TABLE made_by_llm (n int)",
        "CREATE TABLE agent.made_by_llm (n int)",
        "CREATE TEMP TABLE made_by_llm (n int)",
        "CREATE SCHEMA made_by_llm",
        "DROP TABLE stations",
        "ALTER TABLE stations ADD COLUMN n int",
        "CREATE ROLE made_by_llm",
        # Even with the read-only default switched off, the privileges still refuse.
        "SET default_transaction_read_only = off; DELETE FROM stations",
    ):
        assert refused(llm, statement), statement


def test_a_read_only_transaction_stops_what_privileges_cannot(llm: sqlalchemy.Engine) -> None:
    # No privilege stops these two, so whoever runs an LLM's SQL must run it like this.
    for statement in (
        "SELECT lo_from_bytea(0, 'kept for ever')",
        "ALTER ROLE CURRENT_USER RESET ALL",
    ):
        with llm.connect() as connection:
            connection.execute(sqlalchemy.text("SET TRANSACTION READ ONLY"))
            with pytest.raises(sqlalchemy.exc.InternalError) as refusal:
                connection.execute(sqlalchemy.text(statement))
            assert isinstance(refusal.value.orig, psycopg.errors.ReadOnlySqlTransaction), statement
            connection.rollback()


def test_the_agent_login_reads_everything_but_writes_only_its_own_schema(
    agent: sqlalchemy.Engine,
) -> None:
    for name in (*LLM_READS, *LLM_HIDDEN):
        run(agent, f"SELECT * FROM {name} LIMIT 1")
    for statement in (
        "INSERT INTO stations (station_id) VALUES (1)",
        "UPDATE stations SET name = 'x'",
        "DELETE FROM flows_15min",
        "TRUNCATE fetch_log",
        "CREATE TABLE made_by_agent (n int)",
        "CREATE TABLE agent.made_by_agent (n int)",
        "CREATE TEMP TABLE made_by_agent (n int)",
        "DROP TABLE agent.tool_calls",
        "ALTER TABLE agent.plans ADD COLUMN n int",
        "CREATE ROLE made_by_agent",
    ):
        assert refused(agent, statement), statement
    for name in AGENT_TABLES:
        # Each statement really runs (and is rolled back): no privilege is missing.
        run(agent, f"SELECT * FROM agent.{name} LIMIT 1")
        run(agent, f"DELETE FROM agent.{name}")
        run(agent, f"UPDATE agent.{name} SET {first_column(agent, name)} = NULL WHERE false")
    with agent.connect() as connection:
        connection.execute(
            sqlalchemy.text(
                "INSERT INTO agent.forecast_runs (forecast_run_id, source, model, settings, as_of,"
                " run_kind, started_at, status) VALUES (gen_random_uuid(), 'baseline', 'm',"
                " '{}', now(), 'replay', now(), 'ok')"
            )
        )
        assert connection.scalar(sqlalchemy.text("SELECT count(*) FROM agent.forecast_runs")) == 1
        connection.rollback()


def first_column(engine: sqlalchemy.Engine, table: str) -> str:
    """The name of the first column of a table in schema `agent`."""
    with engine.connect() as connection:
        return sqlalchemy.inspect(connection).get_columns(table, schema="agent")[0]["name"]


def test_tables_and_functions_made_later_get_the_same_rules(
    owner: sqlalchemy.Engine, agent: sqlalchemy.Engine, llm: sqlalchemy.Engine
) -> None:
    with owner.begin() as connection:
        connection.execute(sqlalchemy.text("CREATE TABLE agent.later (n serial PRIMARY KEY)"))
        connection.execute(sqlalchemy.text("CREATE TABLE later_collected (n int)"))
        connection.execute(
            sqlalchemy.text(
                "CREATE FUNCTION later_function() RETURNS int LANGUAGE sql AS 'SELECT 1'"
            )
        )
    try:
        run(llm, "SELECT * FROM agent.later")
        assert refused(llm, "INSERT INTO agent.later DEFAULT VALUES")
        # A new collected table stays hidden from the LLM until someone grants it.
        assert refused(llm, "SELECT * FROM later_collected")
        assert refused(llm, "SELECT later_function()")
        run(agent, "INSERT INTO agent.later DEFAULT VALUES")
        run(agent, "SELECT * FROM later_collected")
        assert refused(agent, "INSERT INTO later_collected VALUES (1)")
    finally:
        with owner.begin() as connection:
            connection.execute(sqlalchemy.text("DROP TABLE agent.later, later_collected"))
            connection.execute(sqlalchemy.text("DROP FUNCTION later_function()"))


def apply_again_over_itself(config: alembic.config.Config) -> None:
    """Apply every revision above `BEFORE_ROLES` once more, each over its own result.

    Revision e5a1d8c3f702 took columns out of two views that 09e155908d2c replaces
    in place, so the revisions below it run again only with the database below it.
    """
    alembic.command.downgrade(config, BEFORE_HOURLY_JOB)
    alembic.command.stamp(config, BEFORE_ROLES)
    alembic.command.upgrade(config, "head")
    alembic.command.stamp(config, BEFORE_HOURLY_JOB)
    alembic.command.upgrade(config, "head")


def test_the_roles_revision_can_be_undone_and_applied_again(
    database_url: str, owner: sqlalchemy.Engine, llm: sqlalchemy.Engine
) -> None:
    config = alembic_config(database_url)

    def group_roles() -> list[str]:
        with owner.connect() as connection:
            return list(
                connection.scalars(
                    sqlalchemy.text(
                        "SELECT rolname FROM pg_roles WHERE rolname IN ('agent_rw', 'llm_ro')"
                        " ORDER BY 1"
                    )
                )
            )

    # With a member login still there, as on live.
    alembic.command.downgrade(config, BEFORE_ROLES)
    try:
        assert group_roles() == []
        assert refused(llm, "SELECT * FROM station_hourly LIMIT 1")
        run(llm, "CREATE TEMP TABLE allowed_again (n int)")
    finally:
        alembic.command.upgrade(config, "head")

    assert group_roles() == ["agent_rw", "llm_ro"]
    assert refused(llm, "CREATE TEMP TABLE refused_again (n int)")
    # Applying it once more over itself changes nothing and fails on nothing.
    apply_again_over_itself(config)
    assert group_roles() == ["agent_rw", "llm_ro"]


@pytest.fixture(scope="module")
def live_like_url() -> Iterator[str]:
    """An empty database set up like live, with a URL that logs in as its migration login.

    On live no login is a superuser: a role that cannot log in owns the database, and
    the login that runs the migrations is a member of it and may create roles. A
    superuser skips every permission check, so only a login like this one shows
    whether a migration may really run there. Roles are shared by every database of
    a server, so this needs a server of its own.
    """
    with testcontainers.community.postgres.PostgresContainer(
        "postgres:17", driver="psycopg"
    ) as postgres:
        password = secrets.token_hex(16)
        superuser = sqlalchemy.create_engine(postgres.get_connection_url())
        with superuser.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            for statement in (
                "CREATE ROLE database_owner NOLOGIN",
                f"CREATE ROLE migrator LOGIN CREATEROLE PASSWORD '{password}' IN ROLE database_owner",
                "CREATE DATABASE live_like OWNER database_owner",
            ):
                connection.execute(sqlalchemy.text(statement))
        url = superuser.url.set(username="migrator", password=password, database="live_like")
        superuser.dispose()
        yield url.render_as_string(hide_password=False)


def test_the_roles_revision_can_be_undone_by_a_login_like_the_live_one(live_like_url: str) -> None:
    config = alembic_config(live_like_url)
    alembic.command.upgrade(config, "head")
    migrator = sqlalchemy.create_engine(live_like_url)
    try:
        with migrator.begin() as connection:
            # A member login, as Terraform makes on live.
            connection.execute(sqlalchemy.text("CREATE ROLE member LOGIN IN ROLE llm_ro"))

        alembic.command.downgrade(config, BEFORE_ROLES)

        with migrator.connect() as connection:
            left = connection.scalars(
                sqlalchemy.text(
                    "SELECT rolname FROM pg_roles"
                    " WHERE rolname IN ('agent_rw', 'llm_ro', 'member') ORDER BY 1"
                )
            ).all()
            temporary = connection.scalar(
                sqlalchemy.text(
                    "SELECT has_database_privilege('member', current_database(), 'TEMPORARY')"
                )
            )
        assert left == ["member"]
        assert temporary is True
        alembic.command.upgrade(config, "head")
        # Once more over itself, as the same login: nothing fails.
        apply_again_over_itself(config)
    finally:
        migrator.dispose()
