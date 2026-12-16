"""The answer-key judge's role: the 12 station-data relations behind the agent's views, nothing else.

The judge works out a day's real problems from the whole day and after. It must
never read what the agent decided, ran or found, nor the evals, so it reads through
its own role, `answer_key_ro`, granted relation by relation in schema public. Every
test here runs as a password login that is a member of that role only, on a
database set up like live (no superuser).
"""

import datetime
from collections.abc import Iterator

import psycopg.errors
import pytest
import sqlalchemy
import sqlalchemy.exc

from tests.agent_rows import station_hour
from tests.test_asof import live_like_database, make_login
from velib.agent.evals import answer_key
from velib.agent.review import sql
from velib.agent.review.sql import QueryFailed
from velib.models import StationHour

# ruff: noqa: S608 - every statement here is built from fixed relation names

ROLE = "answer_key_ro"
STATION_DATA = {
    "calendar_hourly",
    "flows_15min",
    "network_hourly",
    "station_hourly",
    "station_hourly_model",
    "station_neighbours",
    "station_neighbours_hourly",
    "station_status_15min",
    "station_weather_point",
    "stations",
    "weather_actuals_hourly",
    "weather_forecasts_hourly",
}


@pytest.fixture(scope="module")
def migrator() -> Iterator[sqlalchemy.Engine]:
    """The migration login of a live-like database at head."""
    with live_like_database() as url:
        engine = sqlalchemy.create_engine(url)
        yield engine
        engine.dispose()


@pytest.fixture(scope="module")
def judge(migrator: sqlalchemy.Engine) -> Iterator[sqlalchemy.Engine]:
    """A login like the judge's: a member of the answer-key role only."""
    engine = sqlalchemy.create_engine(make_login(migrator, "test_answer_key", ROLE))
    yield engine
    engine.dispose()


def _rows(engine: sqlalchemy.Engine, query: str) -> list[tuple[object, ...]]:
    with engine.begin() as connection:
        return [tuple(row) for row in connection.execute(sqlalchemy.text(query))]


def test_the_role_reads_exactly_the_station_data(judge: sqlalchemy.Engine) -> None:
    readable = _rows(
        judge,
        "SELECT table_schema, table_name FROM information_schema.tables"
        " WHERE table_schema NOT IN ('pg_catalog', 'information_schema')"
        " AND has_table_privilege(format('%I.%I', table_schema, table_name), 'SELECT')",
    )

    assert set(readable) == {("public", name) for name in STATION_DATA}
    for name in STATION_DATA:
        _rows(judge, f"SELECT * FROM public.{name} LIMIT 1")


@pytest.mark.parametrize(
    "name",
    [
        "agent.decisions",
        "agent.agent_runs",
        "agent.anomalies",
        "agent.tool_calls",
        "agent.evals",
        "asof.decisions",
    ],
)
def test_the_agent_s_tables_are_refused(judge: sqlalchemy.Engine, name: str) -> None:
    with pytest.raises(sqlalchemy.exc.ProgrammingError) as refused:
        _rows(judge, f"SELECT * FROM {name} LIMIT 1")
    assert isinstance(refused.value.orig, psycopg.errors.InsufficientPrivilege)


def test_the_role_is_handed_no_relation_made_later(migrator: sqlalchemy.Engine) -> None:
    assert _rows(
        migrator,
        "SELECT count(*) FROM pg_default_acl, aclexplode(defaclacl) AS acl"
        f" WHERE acl.grantee = '{ROLE}'::regrole",
    ) == [(0,)]


async def test_the_judge_s_queries_read_the_station_data_with_no_clock_and_nothing_else(
    migrator: sqlalchemy.Engine, judge: sqlalchemy.Engine
) -> None:
    """Through the agent's own gate, as the judge's login: any time, no agent table."""
    later = datetime.datetime(2027, 6, 1, 8, tzinfo=datetime.UTC)
    with migrator.begin() as connection:
        connection.execute(sqlalchemy.insert(StationHour), [station_hour(7, later)])
    engine = sql.make_query_engine(judge.url.render_as_string(hide_password=False))
    tools = answer_key.WholeDayTools(sql.QueryRunner(engine, ("public",)), search=None)
    try:
        # A row far past any clock the agent runs at: nothing cuts it.
        found = await tools.query(
            "SELECT count(*) AS n FROM station_hourly WHERE ts = '2027-06-01 08:00+00'"
        )
        refused = []
        for query in (
            "SELECT * FROM decisions",
            "SELECT * FROM agent.decisions",
            "DELETE FROM stations",
        ):
            try:
                await tools.query(query)
            except QueryFailed as failure:
                refused.append(str(failure))
    finally:
        await engine.dispose()

    assert found.columns == ["n"]
    assert found.rows == [[1]]
    assert len(refused) == 3
