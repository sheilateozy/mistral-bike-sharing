"""No LLM login can read the eval's score rows (`agent.evals`): the agent must never see its scores.

Revision 5d48d6a6f74e gives `llm_ro` SELECT on every new table in schema agent by
default; the evals revision takes it back. Each login here is a member of one LLM
role only, on a database set up like live (no superuser), as the live logins `llm`,
`llm_replay` and `llm_station` are.
"""

from collections.abc import Iterator

import alembic.command
import psycopg.errors
import pytest
import sqlalchemy
import sqlalchemy.exc

from tests.conftest import alembic_config
from tests.test_asof import live_like_database, make_login

BEFORE_EVALS = "c71e4d9a2b58"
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
    with migrator.connect() as connection:
        granted = connection.scalar(
            sqlalchemy.text("SELECT has_table_privilege(:role, 'agent.evals', 'SELECT')"),
            {"role": LLM_ROLES[login]},
        )
    assert not granted
    engine = sqlalchemy.create_engine(make_login(migrator, f"test_{login}", LLM_ROLES[login]))
    try:
        with (
            engine.connect() as connection,
            pytest.raises(sqlalchemy.exc.ProgrammingError) as refused,
        ):
            connection.execute(sqlalchemy.text("SELECT * FROM agent.evals"))
        assert isinstance(refused.value.orig, psycopg.errors.InsufficientPrivilege)
    finally:
        engine.dispose()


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
            sqlalchemy.text("SELECT has_table_privilege('llm_ro', 'agent.evals', 'SELECT')")
        )
