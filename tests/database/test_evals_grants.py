"""No login for the agent's SQL can read the eval's score rows (`agent.evals`): the agent must never see its scores.

Revision 5d48d6a6f74e gave `llm_ro` SELECT on every new table in schema agent by
default. Revision 4e7b65011bee, before the evals revision, drops `llm_ro` and
`llm_asof_ro` (the logins `llm` and `llm_replay` went with the nightly agent), so the
evals revision takes that right back only if `llm_ro` is still there. Each login here
is a member of one role for the agent's SQL only, on a database set up like live (no superuser), as
the live login `llm_station` is; a role that no longer exists is checked to be gone.
"""

import importlib.resources
from collections.abc import Iterator

import alembic.command
import psycopg.errors
import pytest
import sqlalchemy
import sqlalchemy.exc

from tests.conftest import alembic_config
from tests.database.test_asof import live_like_database, make_login

BEFORE_EVALS = "4e7b65011bee"
LLM_ROLES = {"llm": "llm_ro", "llm_replay": "llm_asof_ro", "llm_station": "llm_asof_station_ro"}


@pytest.fixture(scope="module")
def migrator() -> Iterator[sqlalchemy.Engine]:
    """The login that ran the migrations on a live-like database."""
    with live_like_database() as url:
        engine = sqlalchemy.create_engine(url)
        yield engine
        engine.dispose()


@pytest.mark.parametrize("login", sorted(LLM_ROLES))
def test_no_llm_login_can_read_the_score_rows(migrator: sqlalchemy.Engine, login: str) -> None:
    """Each role for the agent's SQL that exists can't read the table.

    The old roles `llm_ro` and `llm_asof_ro` (logins `llm`, `llm_replay`) were dropped by
    4e7b65011bee, before the evals revision: for them the case only checks they're gone.
    """
    role = LLM_ROLES[login]
    with migrator.connect() as connection:
        if not connection.scalar(
            sqlalchemy.text("SELECT count(*) FROM pg_roles WHERE rolname = :role"), {"role": role}
        ):
            return
        granted = connection.scalar(
            sqlalchemy.text("SELECT has_table_privilege(:role, 'agent.evals', 'SELECT')"),
            {"role": role},
        )
    assert not granted
    engine = sqlalchemy.create_engine(make_login(migrator, f"test_{login}", role))
    try:
        with (
            engine.connect() as connection,
            pytest.raises(sqlalchemy.exc.ProgrammingError) as refused,
        ):
            connection.execute(sqlalchemy.text("SELECT * FROM agent.evals"))
        assert isinstance(refused.value.orig, psycopg.errors.InsufficientPrivilege)
    finally:
        engine.dispose()


def test_the_revision_runs_with_the_old_llm_role_already_gone(migrator: sqlalchemy.Engine) -> None:
    """The removal revision dropped `llm_ro` first; the evals revision must not need it."""
    with migrator.connect() as connection:
        assert not connection.scalar(
            sqlalchemy.text("SELECT count(*) FROM pg_roles WHERE rolname = 'llm_ro'")
        )
        assert sqlalchemy.inspect(connection).has_table("evals", schema="agent")


def test_the_agent_role_still_writes_the_score_rows(migrator: sqlalchemy.Engine) -> None:
    with migrator.connect() as connection:
        assert connection.scalar(
            sqlalchemy.text("SELECT has_table_privilege('agent_rw', 'agent.evals', 'INSERT')")
        )


def test_the_evals_revision_can_be_undone_and_applied_again(migrator: sqlalchemy.Engine) -> None:
    config = alembic_config(migrator.url.render_as_string(hide_password=False))
    alembic.command.downgrade(config, BEFORE_EVALS)
    try:
        with migrator.connect() as connection:
            assert not sqlalchemy.inspect(connection).has_table("evals", schema="agent")
    finally:
        alembic.command.upgrade(config, "head")
    with migrator.connect() as connection:
        assert sqlalchemy.inspect(connection).has_table("evals", schema="agent")
        assert not connection.scalar(
            sqlalchemy.text(
                "SELECT count(*) FROM pg_roles WHERE rolname LIKE 'llm%'"
                " AND has_table_privilege(oid, 'agent.evals', 'SELECT')"
            )
        )


def test_nothing_the_agent_reads_names_the_score_rows() -> None:
    """Its instructions and query_data's description: neither may point it at its own scores."""
    station = importlib.resources.files("velib") / "agent" / "station_agent" / "prompts"
    for name in ("instructions.md", "query_data_tool.md"):
        assert "evals" not in (station / name).read_text(encoding="utf-8"), name
