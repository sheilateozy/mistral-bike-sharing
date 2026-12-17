"""The activity page's role, `web_ro` (revision affb63bd59f5): it reads exactly the tables
the page shows, writes nothing, creates nothing and gets nothing made later.

The database is set up like live (no superuser, see `live_like_database`), so a
missing or extra right can't hide behind one. tests/web/test_api.py checks that
the page works through this role with no more rights.
"""

from collections.abc import Iterator

import alembic.command
import psycopg.errors
import pytest
import sqlalchemy
import sqlalchemy.exc

from tests.conftest import alembic_config
from tests.database.test_asof import live_like_database, make_login

ROLE = "web_ro"
BEFORE_WEB_ROLE = "3da93b6ccdc7"
READS = {
    "agent.agent_runs",
    "agent.tool_calls",
    "agent.agent_hours",
    "agent.needs",
    "agent.anomalies",
    "agent.decisions",
    "agent.evals",
    "public.stations",
}
# Every right a role can hold on a table or view, and on a sequence or a schema.
TABLE_RIGHTS = ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER")


@pytest.fixture(scope="module")
def migrator() -> Iterator[sqlalchemy.Engine]:
    """The login that ran the migrations on a live-like database: it owns every table."""
    with live_like_database() as url:
        engine = sqlalchemy.create_engine(url)
        yield engine
        engine.dispose()


@pytest.fixture(scope="module")
def web(migrator: sqlalchemy.Engine) -> Iterator[sqlalchemy.Engine]:
    """A login like `web`: a member of `web_ro` and nothing else."""
    engine = sqlalchemy.create_engine(make_login(migrator, "test_web", ROLE))
    yield engine
    engine.dispose()


def _held(migrator: sqlalchemy.Engine, right: str) -> set[str]:
    """Every table, view or materialized view outside the system schemas on which the
    role holds `right`, whole or on any column, directly, through PUBLIC or a member role."""
    with migrator.connect() as connection:
        rows = connection.execute(
            sqlalchemy.text(
                """
                SELECT n.nspname || '.' || c.relname
                FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE c.relkind IN ('r', 'p', 'v', 'm', 'f')
                  AND n.nspname NOT IN ('pg_catalog', 'information_schema')
                  AND n.nspname NOT LIKE 'pg_toast%'
                  AND (has_table_privilege(:role, c.oid, :right)
                       OR (:right IN ('SELECT', 'INSERT', 'UPDATE', 'REFERENCES')
                           AND has_any_column_privilege(:role, c.oid, :right)))
                """
            ),
            {"role": ROLE, "right": right},
        )
        return {name for (name,) in rows}


def _refused(engine: sqlalchemy.Engine, statement: str) -> bool:
    """Whether the database refuses `statement` for lack of a privilege (nothing stays)."""
    try:
        with engine.connect() as connection:
            connection.execute(sqlalchemy.text(statement))
            connection.rollback()
    except sqlalchemy.exc.ProgrammingError as error:
        if isinstance(error.orig, psycopg.errors.InsufficientPrivilege):
            return True
        raise
    return False


def test_the_role_reads_exactly_the_tables_the_page_shows(migrator: sqlalchemy.Engine) -> None:
    assert _held(migrator, "SELECT") == READS


@pytest.mark.parametrize("right", TABLE_RIGHTS[1:])
def test_the_role_holds_no_other_right_on_any_table(
    migrator: sqlalchemy.Engine, right: str
) -> None:
    assert _held(migrator, right) == set()


def test_the_role_may_create_nothing_and_use_no_sequence(migrator: sqlalchemy.Engine) -> None:
    with migrator.connect() as connection:
        schemas = connection.scalars(
            sqlalchemy.text(
                "SELECT nspname FROM pg_namespace WHERE has_schema_privilege(:role, oid, 'CREATE')"
            ),
            {"role": ROLE},
        ).all()
        sequences = connection.scalars(
            sqlalchemy.text(
                "SELECT relname FROM pg_class WHERE relkind = 'S'"
                " AND (has_sequence_privilege(:role, oid, 'USAGE')"
                "      OR has_sequence_privilege(:role, oid, 'SELECT')"
                "      OR has_sequence_privilege(:role, oid, 'UPDATE'))"
            ),
            {"role": ROLE},
        ).all()
        member_of = connection.scalars(
            sqlalchemy.text(
                "SELECT r.rolname FROM pg_auth_members m JOIN pg_roles r ON r.oid = m.roleid"
                " WHERE m.member = (SELECT oid FROM pg_roles WHERE rolname = :role)"
            ),
            {"role": ROLE},
        ).all()
        defaults = connection.scalar(
            sqlalchemy.text(
                "SELECT count(*) FROM pg_default_acl, aclexplode(defaclacl) AS acl"
                " WHERE acl.grantee = (SELECT oid FROM pg_roles WHERE rolname = :role)"
            ),
            {"role": ROLE},
        )
    assert schemas == []
    assert sequences == []
    assert member_of == []
    assert defaults == 0


def test_the_login_writes_nothing_and_reads_nothing_else(web: sqlalchemy.Engine) -> None:
    for statement in (
        "INSERT INTO stations (station_id) VALUES (1)",
        "UPDATE stations SET name = 'x'",
        "DELETE FROM stations",
        "TRUNCATE stations",
        "UPDATE agent.decisions SET agent_run_id = NULL",
        "DELETE FROM agent.evals",
        "INSERT INTO agent.evals (metric, run_kind) VALUES ('x', 'live')",
        "CREATE TABLE agent.made_by_web (n int)",
        "CREATE TABLE public.made_by_web (n int)",
        "DROP TABLE stations",
        "ALTER TABLE agent.needs ADD COLUMN n int",
        "SELECT * FROM public.flows_15min LIMIT 1",
        "SELECT * FROM public.station_status_15min LIMIT 1",
        "SELECT * FROM agent.forecasts LIMIT 1",
        "SELECT * FROM asof.decisions LIMIT 1",
        "SELECT * FROM alembic_version",
    ):
        assert _refused(web, statement), statement
    with web.connect() as connection:
        for name in sorted(READS):
            connection.execute(sqlalchemy.text(f"SELECT * FROM {name} LIMIT 1"))  # noqa: S608 - names from READS above


def test_a_table_made_later_stays_unreadable(
    migrator: sqlalchemy.Engine, web: sqlalchemy.Engine
) -> None:
    with migrator.begin() as connection:
        connection.execute(sqlalchemy.text("CREATE TABLE agent.made_later (n int)"))
    try:
        assert _refused(web, "SELECT * FROM agent.made_later")
    finally:
        with migrator.begin() as connection:
            connection.execute(sqlalchemy.text("DROP TABLE agent.made_later"))


def test_the_revision_can_be_undone_and_applied_again() -> None:
    """Undone, the role is gone and its login (kept) reads nothing; applied again, it reads."""
    with live_like_database() as url:
        config = alembic_config(url)
        migrator = sqlalchemy.create_engine(url)
        web = sqlalchemy.create_engine(make_login(migrator, "test_web_again", ROLE))
        try:
            alembic.command.downgrade(config, BEFORE_WEB_ROLE)
            with migrator.connect() as connection:
                assert not connection.scalar(
                    sqlalchemy.text("SELECT count(*) FROM pg_roles WHERE rolname = :role"),
                    {"role": ROLE},
                )
            assert _refused(web, "SELECT * FROM public.stations LIMIT 1")
            alembic.command.upgrade(config, "head")
            with migrator.begin() as connection:
                connection.execute(sqlalchemy.text(f"GRANT {ROLE} TO test_web_again"))
            assert not _refused(web, "SELECT * FROM public.stations LIMIT 1")
        finally:
            web.dispose()
            migrator.dispose()
