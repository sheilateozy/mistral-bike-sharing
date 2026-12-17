"""The station agent's role: exactly its asof views, and every table its `query_data` text names.

The hourly job's LLM must never be able to tell a live run from a replay, nor read
past its clock. So it reads through its own role, `llm_asof_station_ro`, granted
view by view, and the job refuses to start on any login that reads other than
those views. Every test here runs as a password login that is a member of that
role only, on a database set up like live (no superuser).
"""

import datetime
import importlib.resources
import importlib.util
import pathlib
import re
import types
from collections.abc import AsyncIterator, Iterator
from typing import Any

import psycopg.errors
import pytest
import sqlalchemy
import sqlalchemy.exc

from tests.database.test_agent_tables import agent_run
from tests.database.test_asof import live_like_database, make_login
from tests.database.test_asof_hourly_job import (
    anomaly,
    decision,
    forecast,
    forecast_run,
    hour,
    need,
)
from velib.agent.job.setup import check_login
from velib.agent.station_agent.prompts import system_message as station_prompt
from velib.agent.station_agent.tools import check_sql, query_data, run_sql
from velib.agent.tables import (
    AgentHour,
    AgentRun,
    Anomaly,
    Forecast,
    ForecastRun,
    Need,
    StationDecision,
)

# ruff: noqa: S608 - every statement here is built from view names read from the database

REPO = pathlib.Path(__file__).resolve().parents[2]
STATION_ROLE = "llm_asof_station_ro"
CLOCK = datetime.datetime(2026, 12, 12, 14, tzinfo=datetime.UTC)
HOUR = datetime.timedelta(hours=1)
REPLAY_LABEL = "backfill-nov"
# Column names no view the station agent reads may have: the run set, run ids that
# lead to it, and wall-clock times, which in a replay fall days after the clock.
TELLS = {
    "run_kind",
    "label",
    "hour_id",
    "agent_run_id",
    "saved_at",
    "model",
    "settings",
    "started_at",
    "finished_at",
    "published_at",
}

type Row = dict[str, Any]


# The whole description of the station agent's `query_data`: the tables it is told of.
TOOL_TEXT = station_prompt.LOOKUP_TOOLS[0]["function"]["description"]


def _replay_rows() -> list[tuple[type, list[Row]]]:
    """A labelled replay set in every agent table behind schema asof."""
    replay = {"run_kind": "replay", "label": REPLAY_LABEL}
    run = forecast_run(1, as_of=CLOCK - 24 * HOUR, **replay)
    earlier = hour(1, CLOCK - 2 * HOUR, **replay)
    return [
        (ForecastRun, [run]),
        (Forecast, [forecast(run, 3.0)]),
        (AgentRun, [agent_run(**replay)]),
        (AgentHour, [earlier]),
        (Need, [need(earlier, 1)]),
        (Anomaly, [anomaly(earlier, 1, run["forecast_run_id"])]),
        (StationDecision, [decision(earlier, 1)]),
    ]


@pytest.fixture(scope="module")
def migrator() -> Iterator[sqlalchemy.Engine]:
    """The migration login of a live-like database, holding one replay set everywhere."""
    with live_like_database() as url:
        engine = sqlalchemy.create_engine(url)
        with engine.begin() as connection:
            for model, rows in _replay_rows():
                connection.execute(sqlalchemy.insert(model), rows)
        yield engine
        engine.dispose()


@pytest.fixture(scope="module")
def station(migrator: sqlalchemy.Engine) -> Iterator[sqlalchemy.Engine]:
    """A login like the hourly job's query login: a member of the station role only."""
    engine = sqlalchemy.create_engine(make_login(migrator, "test_station", STATION_ROLE))
    yield engine
    engine.dispose()


def at_clock(engine: sqlalchemy.Engine, query: str) -> list[tuple[Any, ...]]:
    """The rows of `query` with the clock set and only schema asof searched, as the job runs."""
    with engine.begin() as connection:
        connection.execute(
            sqlalchemy.text("SELECT set_config('velib.as_of', :clock, true)"),
            {"clock": (CLOCK + 3 * 24 * HOUR).isoformat()},
        )
        connection.execute(sqlalchemy.text("SELECT set_config('search_path', 'asof', true)"))
        return [tuple(row) for row in connection.execute(sqlalchemy.text(query))]


def readable_views(station: sqlalchemy.Engine) -> list[str]:
    """The asof views the station login can read, as information_schema shows them to it."""
    return [
        name
        for (name,) in at_clock(
            station,
            "SELECT table_name FROM information_schema.tables"
            " WHERE table_schema = 'asof' ORDER BY 1",
        )
    ]


def asof_views(migrator: sqlalchemy.Engine) -> set[str]:
    """Every view of schema asof."""
    return {
        name
        for (name,) in at_clock(migrator, "SELECT viewname FROM pg_views WHERE schemaname = 'asof'")
    }


def described_tables() -> dict[str, set[str]]:
    """Each table the `query_data` text describes, with every name it gives under it.

    A name is any word in backticks, in the key or in a table's first column; a
    word like `ts = 2026-12-12 14:00+00` gives `ts` only.
    """
    described = {}
    for section in re.split(r"^## ", TOOL_TEXT, flags=re.MULTILINE)[1:]:
        name = section.split(":", 1)[0].strip()
        section = section.split("\n# ", 1)[0]  # the last table ends where the example starts
        named: set[str] = set()
        for quoted in re.findall(r"`([^`]*)`", section):
            named |= set(re.findall(r"\b[a-z_][a-z_0-9]*\b", quoted))
        described[name] = named
    return described


def test_the_role_reads_exactly_its_views_and_every_table_the_tool_text_names(
    migrator: sqlalchemy.Engine, station: sqlalchemy.Engine
) -> None:
    described = set(described_tables())
    told = described | {"station_weather_point"}  # the weather join's helper

    assert told < asof_views(migrator)
    # A table it isn't told of can't be read by guessing its name either.
    assert set(readable_views(station)) == told
    assert {f"asof.{view}" for view in told} == check_login.ALLOWED
    assert described == {
        "station_hourly",
        "station_hourly_model",
        "flows_15min",
        "station_status_15min",
        "stations",
        "station_neighbours",
        "calendar_hourly",
        "weather_actuals_hourly",
    }
    for table in told:
        at_clock(station, f"SELECT * FROM {table} LIMIT 1")


@pytest.mark.parametrize(
    "name", ["agent.decisions", "agent.agent_runs", "public.station_hourly", "asof.decisions"]
)
def test_the_tables_under_the_views_are_refused(station: sqlalchemy.Engine, name: str) -> None:
    with pytest.raises(sqlalchemy.exc.ProgrammingError) as refused:
        at_clock(station, f"SELECT * FROM {name} LIMIT 1")
    assert isinstance(refused.value.orig, psycopg.errors.InsufficientPrivilege)


def test_the_role_is_handed_no_view_made_later(migrator: sqlalchemy.Engine) -> None:
    # Only a grant made on purpose lets it read a new view: no default privilege names it.
    assert at_clock(
        migrator,
        "SELECT count(*) FROM pg_default_acl, aclexplode(defaclacl) AS acl"
        f" WHERE acl.grantee = '{STATION_ROLE}'::regrole",
    ) == [(0,)]


def test_no_view_the_role_reads_has_a_column_that_tells_a_live_run_from_a_replay(
    station: sqlalchemy.Engine,
) -> None:
    found = at_clock(
        station,
        "SELECT table_name, column_name FROM information_schema.columns"
        f" WHERE table_schema = 'asof' AND column_name IN ({', '.join(repr(t) for t in sorted(TELLS))})",
    )
    assert found == []


def test_no_value_in_any_view_names_a_replay_or_its_label(migrator: sqlalchemy.Engine) -> None:
    tells = re.compile(f"replay|{re.escape(REPLAY_LABEL)}", re.IGNORECASE)
    found = []
    seen = 0
    for view in asof_views(migrator):
        for (row,) in at_clock(migrator, f"SELECT to_jsonb(v)::text FROM {view} AS v"):
            seen += 1
            if tells.search(row):
                found.append((view, row[:120]))

    assert found == []
    # The replay's rows were read, so a label in them would have been caught.
    assert at_clock(migrator, "SELECT count(*) FROM decisions") == [(1,)]
    assert seen > 0


def test_every_column_the_tool_text_names_is_one_the_role_can_select(
    station: sqlalchemy.Engine,
) -> None:
    columns = {
        (table, column)
        for table, column in at_clock(
            station,
            "SELECT table_name, column_name FROM information_schema.columns"
            " WHERE table_schema = 'asof'",
        )
    }
    tables = {table for table, _ in columns}
    # Words in backticks that are SQL or values, not names of the table.
    sql_words = {"using", "on", "and", "or", "null", "true", "false", "working_day", "saturday",
                 "sunday_or_holiday", "agent"}  # fmt: skip
    wrong = []
    for table, named in described_tables().items():
        for name in named - sql_words - tables:
            if (table, name) not in columns and not any(
                (t, name) in columns for t in named & tables
            ):
                wrong.append(f"{table}.{name}")
    assert wrong == []
    # Each column is selectable by the role, as written.
    for table, named in described_tables().items():
        own = sorted(name for name in named if (table, name) in columns)
        assert own, table
        at_clock(station, f"SELECT {', '.join(own)} FROM {table} LIMIT 1")


# Groups that each break one rule of the start-up check, and nothing else.
ONE_WRONG_RIGHT = {
    # Everything the station role has, plus one uncut table or view of another schema.
    "test_plus_hourly": "GRANT SELECT ON public.station_hourly TO test_plus_hourly",
    "test_plus_weather": "GRANT SELECT ON public.weather_actuals_hourly TO test_plus_weather",
    # Plus one column of a raw table: a column grant is a way in too.
    "test_plus_a_column": "GRANT SELECT (station_id) ON agent.decisions TO test_plus_a_column",
    # Plus USAGE on the raw tables' schema, with no table in it.
    "test_plus_agent": "GRANT USAGE ON SCHEMA agent TO test_plus_agent",
    # Everything the station role has but the trips.
    "test_minus_trips": "REVOKE SELECT ON asof.flows_15min FROM test_minus_trips",
    # Every view, but no USAGE on their schema, so none can be read.
    "test_minus_asof": "REVOKE USAGE ON SCHEMA asof FROM test_minus_asof",
}


def _group_like_the_station_role_but(migrator: sqlalchemy.Engine, name: str) -> str:
    """A group with the station role's rights, then the one change ONE_WRONG_RIGHT names.

    Made once per database: a second test that asks for it gets the same group.
    """
    with migrator.begin() as connection:
        made = connection.scalar(
            sqlalchemy.text("SELECT count(*) FROM pg_roles WHERE rolname = :name"),
            {"name": name},
        )
        if made:
            return name
        connection.execute(sqlalchemy.text(f"CREATE ROLE {name} NOLOGIN"))
        connection.execute(sqlalchemy.text(f"GRANT USAGE ON SCHEMA asof TO {name}"))
        for (view,) in connection.execute(
            sqlalchemy.text(
                "SELECT table_name FROM information_schema.role_table_grants"
                f" WHERE grantee = '{STATION_ROLE}' AND privilege_type = 'SELECT'"
            )
        ):
            connection.execute(sqlalchemy.text(f"GRANT SELECT ON asof.{view} TO {name}"))
        connection.execute(sqlalchemy.text(ONE_WRONG_RIGHT[name]))
    return name


@pytest.mark.parametrize(
    ("group", "too_wide"),
    [
        (STATION_ROLE, False),
        ("agent_rw", True),
        *((name, True) for name in ONE_WRONG_RIGHT),
    ],
)
async def test_the_job_starts_only_on_a_query_login_that_reads_exactly_the_allowed_views(
    migrator: sqlalchemy.Engine, group: str, *, too_wide: bool
) -> None:
    if group in ONE_WRONG_RIGHT:
        group = _group_like_the_station_role_but(migrator, group)
    engine = run_sql.make_query_engine(make_login(migrator, f"test_start_{group}", group))
    try:
        if too_wide:
            with pytest.raises(check_login.QueryLoginTooWide):
                await check_login.check_query_login(engine)
        else:
            await check_login.check_query_login(engine)
    finally:
        await engine.dispose()


def _login_script(name: str) -> types.ModuleType:
    """A file of scripts/logins, which holds scripts, not package modules."""
    spec = importlib.util.spec_from_file_location(name, REPO / f"scripts/logins/{name}.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    ("group", "station_like"), [(STATION_ROLE, True), ("test_plus_a_column", False)]
)
def test_check_logins_passes_the_station_login_and_fails_one_that_reads_more(
    migrator: sqlalchemy.Engine, group: str, *, station_like: bool
) -> None:
    check_logins = _login_script("check_logins")
    if group in ONE_WRONG_RIGHT:
        group = _group_like_the_station_role_but(migrator, group)
    url = sqlalchemy.make_url(make_login(migrator, "llm_station", group))
    engine = check_logins.login_engine(url)
    with engine.connect() as login:
        check_logins.set_defaults(login)
    with engine.connect() as login:
        results = dict(check_logins.asof_checks(login, "llm_station", STATION_ROLE))

    # This database has no reading in the last day, so that one check can't pass here.
    del results["llm_station reads asof.station_status_15min up to the clock and not past it"]
    member = "llm_station is a member of llm_asof_station_ro only, with no admin flag"
    assert results.pop(member) == station_like
    assert all(results.values()), results
    assert check_logins.passes_the_start_up_check(url) == station_like


# How a retired login is set up in each case below, and whether check_logins passes it.
RETIRED_CASES = {
    "gone": (None, True),
    "bare": ("", True),
    "member": ("IN ROLE agent_rw", False),
    # A role with no rights at all: the membership alone must fail the check.
    "empty_group": ("IN ROLE test_retired_group", False),
    "column": ("GRANT SELECT (station_id) ON agent.decisions TO {login}", False),
    "write": ("GRANT INSERT ON public.stations TO {login}", False),
    "view": ("GRANT SELECT ON asof.needs TO {login}", False),
    # Rights only a whole table carries: no column grant stands in for them.
    "delete": ("GRANT DELETE ON agent.decisions TO {login}", False),
    "truncate": ("GRANT TRUNCATE ON public.stations TO {login}", False),
    # Write paths outside tables and views.
    "sequence": ("GRANT UPDATE ON SEQUENCE public.backfill_log_id_seq TO {login}", False),
    "create": ("GRANT CREATE ON SCHEMA agent TO {login}", False),
}


@pytest.mark.parametrize(("case", "passes"), [(c, ok) for c, (_, ok) in RETIRED_CASES.items()])
def test_check_logins_passes_a_retired_login_only_with_no_role_and_no_privilege(
    migrator: sqlalchemy.Engine, case: str, *, passes: bool
) -> None:
    check_logins = _login_script("check_logins")
    retired = f"test_retired_{case}"
    setup = RETIRED_CASES[case][0]
    with migrator.begin() as connection:
        connection.execute(sqlalchemy.text(f"DROP ROLE IF EXISTS {retired}"))
        if not connection.scalar(
            sqlalchemy.text("SELECT count(*) FROM pg_roles WHERE rolname = 'test_retired_group'")
        ):
            connection.execute(sqlalchemy.text("CREATE ROLE test_retired_group NOLOGIN"))
        if setup is not None:
            member_of = setup if setup.startswith("IN ROLE") else ""
            connection.execute(sqlalchemy.text(f"CREATE ROLE {retired} LOGIN {member_of}"))
            if setup.startswith("GRANT"):
                connection.execute(sqlalchemy.text(setup.format(login=retired)))
    # Asked as a login like `agent`, the one check_logins already connects as.
    url = sqlalchemy.make_url(make_login(migrator, "test_retired_checker", "agent_rw"))
    try:
        with check_logins.login_engine(url).connect() as checker:
            results = check_logins.retired_login_checks(checker, (retired,))
    finally:
        with migrator.begin() as connection:
            connection.execute(sqlalchemy.text("DROP ROLE IF EXISTS test_retired_checker"))
            if setup is not None and setup.startswith("GRANT"):
                revoke = setup.replace("GRANT", "REVOKE", 1).replace(" TO ", " FROM ")
                connection.execute(sqlalchemy.text(revoke.format(login=retired)))
            connection.execute(sqlalchemy.text(f"DROP ROLE IF EXISTS {retired}"))

    assert results
    assert all(retired in name for name, _ in results)
    assert all(ok for _, ok in results) == passes, results


def test_check_logins_proves_agent_writes_its_own_schema_only_and_keeps_no_row(
    migrator: sqlalchemy.Engine,
) -> None:
    check_logins = _login_script("check_logins")
    url = sqlalchemy.make_url(make_login(migrator, "test_like_agent", "agent_rw"))
    runs = sqlalchemy.select(sqlalchemy.func.count()).select_from(ForecastRun)
    with migrator.connect() as connection:
        before = connection.scalar(runs)
    with check_logins.login_engine(url).connect() as login:
        results = check_logins.agent_checks(login)
    with migrator.connect() as connection:
        assert connection.scalar(runs) == before
    assert len(results) == 5
    assert all(ok for _, ok in results), results


def test_check_logins_fails_an_agent_login_that_may_write_a_collected_table(
    migrator: sqlalchemy.Engine,
) -> None:
    check_logins = _login_script("check_logins")
    url = sqlalchemy.make_url(make_login(migrator, "test_wide_agent", "agent_rw"))
    with migrator.begin() as connection:
        connection.execute(sqlalchemy.text("GRANT INSERT ON public.stations TO test_wide_agent"))
    # Whatever a permitted INSERT then meets, such as a missing value, is no refusal.
    with (
        check_logins.login_engine(url).connect() as login,
        pytest.raises(sqlalchemy.exc.IntegrityError),
    ):
        check_logins.agent_checks(login)


def test_the_connection_caps_are_set_and_read_back(migrator: sqlalchemy.Engine) -> None:
    script = _login_script("limit_login_connections")
    make_login(migrator, "test_capped_one", "agent_rw")
    make_login(migrator, "test_capped_two", "agent_rw")
    with migrator.begin() as connection:
        held = script.set_limits(connection, {"test_capped_one": 3, "test_capped_two": 7})
    assert held == {"test_capped_one": 3, "test_capped_two": 7}


def test_check_logins_checks_the_two_retired_logins_by_default() -> None:
    assert _login_script("check_logins").RETIRED_LOGINS == ("llm", "llm_replay")


def _tool_text_examples() -> list[str]:
    """Every SQL example in the `query_data` text."""
    return re.findall(r"```sql\n(.*?)```", TOOL_TEXT, re.DOTALL)


@pytest.fixture
async def gated(station: sqlalchemy.Engine) -> AsyncIterator[query_data.ClockedQueries]:
    """The station agent's queries, as the job makes them: the station login, schema asof."""
    engine = run_sql.make_query_engine(station.url.render_as_string(hide_password=False))
    yield query_data.ClockedQueries(run_sql.QueryRunner(engine, ("asof",)), CLOCK + 3 * 24 * HOUR)
    await engine.dispose()


async def _through_the_gate(gated: query_data.ClockedQueries, query: str) -> run_sql.QueryResult:
    return await gated.run(gated.prepare(query))


async def test_every_tool_text_example_runs_through_the_gate_as_the_station_login(
    gated: query_data.ClockedQueries,
) -> None:
    examples = _tool_text_examples()
    assert examples
    for example in examples:
        await _through_the_gate(gated, example)


@pytest.mark.parametrize(
    "query",
    [
        "select * from agent_runs",
        "select n.* from needs n join agent.tool_calls t on true",
        "select * from needs where exists (select 1 from agent.agent_runs)",
        "with p as (select * from public.station_hourly) select * from p",
        # A CTE named after a view it may read: its own body reads a table it may not.
        "with decisions as (select * from agent.decisions) select * from decisions",
        # A schema the runner isn't fenced to, even one whose table the login can't read.
        "select * from agent.decisions",
        "select * from public.station_hourly",
        "select * from no_such_table",
    ],
)
async def test_a_relation_off_the_runner_s_list_is_refused_before_the_database_sees_it(
    gated: query_data.ClockedQueries, query: str
) -> None:
    with pytest.raises(check_sql.Refused) as refused:
        await _through_the_gate(gated, query)
    assert str(refused.value).endswith(check_sql.NOT_IN_MAP.format(what="").strip())
    assert "permission" not in str(refused.value)


async def test_a_cte_reads_under_its_own_name_and_the_runner_still_sets_the_clock_itself(
    gated: query_data.ClockedQueries,
) -> None:
    # The runner's own set_config calls (clock, search path, limits) never pass the
    # agent's gate: without the clock, any asof view would fail.
    result = await _through_the_gate(
        gated, "with listed as (select * from stations limit 0) select count(*) from listed"
    )
    assert result.rows == [[0]]


@pytest.mark.parametrize(
    "query",
    [
        "select table_to_xml('pg_views', true, false, '')::text",
        "select table_to_xml('agent.decisions', true, false, '')::text",
        "select database_to_xml(true, false, '')::text",
    ],
)
async def test_no_xml_function_shows_the_station_login_a_view_body_or_a_name(
    gated: query_data.ClockedQueries, query: str
) -> None:
    with pytest.raises(check_sql.Refused, match="isn't available"):
        await _through_the_gate(gated, query)


async def test_an_unreachable_database_is_a_retry_message_even_for_the_first_query() -> None:
    # Nothing listens on port 1: the catalog read that comes first fails to connect.
    engine = run_sql.make_query_engine("postgresql+psycopg://nobody:x@127.0.0.1:1/none")
    try:
        gated = query_data.ClockedQueries(run_sql.QueryRunner(engine, ("asof",)), CLOCK)
        with pytest.raises(run_sql.QueryFailed, match="could not be reached"):
            await _through_the_gate(gated, "select 1 from needs")
    finally:
        await engine.dispose()
