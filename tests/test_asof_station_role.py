"""The station agent's role: exactly the asof views its two table maps describe, nothing more.

The hourly job's LLM must never be able to tell a live run from a replay. Schema
`asof` also serves nightly replays, whose `plans` views show the run set, so the
station agent reads through its own role, `llm_asof_station_ro`, granted view by
view. Every test here runs as a password login that is a member of that role
only, on a database set up like live (no superuser).
"""

import datetime
import importlib.resources
import importlib.util
import pathlib
import re
import types
import uuid
from collections.abc import AsyncIterator, Iterator
from typing import Any

import psycopg.errors
import pytest
import sqlalchemy
import sqlalchemy.exc

import velib
from tests.test_agent_tables import agent_run, plan, plan_curve, plan_score
from tests.test_asof import live_like_database, make_login
from tests.test_asof_hourly_job import (
    anomaly,
    decision,
    forecast,
    forecast_run,
    hour,
    need,
    score,
)
from velib.agent.job import login
from velib.agent.review import queries, sql, statement
from velib.agent.tables import (
    AgentHour,
    AgentRun,
    Anomaly,
    Forecast,
    ForecastRun,
    ForecastScore,
    Need,
    Plan,
    PlanCurve,
    PlanScore,
    StationDecision,
)

# ruff: noqa: S608 - every statement here is built from view names read from the database

REPO = pathlib.Path(__file__).resolve().parents[1]
STATION_ROLE = "llm_asof_station_ro"
NIGHTLY_ONLY = ("plans", "plan_curves", "plan_scores")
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


def _map(*parts: str) -> str:
    """One of the table maps the station agent's prompt ends with."""
    return importlib.resources.files(velib).joinpath(*parts).read_text(encoding="utf-8")


HOURLY_MAP = _map("table_map.md")
STATION_MAP = _map("agent", "review", "station", "table_map_station.md")


def _replay_rows() -> list[tuple[type, list[Row]]]:
    """A labelled replay set in every agent table behind schema asof."""
    replay = {"run_kind": "replay", "label": REPLAY_LABEL}
    run = forecast_run(1, as_of=CLOCK - 24 * HOUR, **replay)
    earlier = hour(1, CLOCK - 2 * HOUR, **replay)
    reviewed = {
        "review": "changed",
        "final_move": -22,
        "reason": f"Replayed in {REPLAY_LABEL} [w1].",
        "agent_run_id": uuid.UUID(int=3),
        "published_at": run["as_of"] + datetime.timedelta(days=4),
    }
    return [
        (ForecastRun, [run]),
        (Forecast, [forecast(run, 3.0)]),
        (ForecastScore, [score(run)]),
        (
            Plan,
            [
                plan(
                    forecast_run_id=run["forecast_run_id"],
                    as_of=run["as_of"],
                    plan_date=run["as_of"].date(),
                    **replay,
                    **reviewed,
                )
            ],
        ),
        (PlanCurve, [plan_curve()]),
        (PlanScore, [plan_score(plan_date=run["as_of"].date())]),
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


def map_views(views: set[str]) -> set[str]:
    """The asof views the two maps name: as a section heading or in backticks."""
    text = HOURLY_MAP + STATION_MAP
    named = set(re.findall(r"`([a-z_0-9]+)", text)) | set(
        re.findall(r"^## ([a-z_0-9]+)", text, flags=re.MULTILINE)
    )
    return named & views


def test_the_role_reads_exactly_the_views_the_maps_describe(
    migrator: sqlalchemy.Engine, station: sqlalchemy.Engine
) -> None:
    views = asof_views(migrator)
    described = map_views(views)

    assert set(readable_views(station)) == described
    assert described == views - set(NIGHTLY_ONLY)
    for view in described:
        at_clock(station, f"SELECT * FROM {view} LIMIT 1")


@pytest.mark.parametrize("name", [*NIGHTLY_ONLY, *(f"asof.{view}" for view in NIGHTLY_ONLY)])
def test_the_nightly_plan_views_are_refused(station: sqlalchemy.Engine, name: str) -> None:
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


def test_no_value_the_role_reads_names_a_replay_or_its_label(station: sqlalchemy.Engine) -> None:
    tells = re.compile(f"replay|{re.escape(REPLAY_LABEL)}", re.IGNORECASE)
    found = []
    seen = 0
    for view in readable_views(station):
        for (row,) in at_clock(station, f"SELECT to_jsonb(v)::text FROM {view} AS v"):
            seen += 1
            if tells.search(row):
                found.append((view, row[:120]))

    assert found == []
    # The replay's rows were read, so a label in them would have been caught.
    assert at_clock(station, "SELECT count(*) FROM decisions") == [(1,)]
    assert seen > 0


def _station_map_columns() -> dict[str, set[str]]:
    """Each table the station map describes: the columns its rows and its key name."""
    described = {}
    for section in re.split(r"^## ", STATION_MAP, flags=re.MULTILINE)[1:]:
        rows = [line for line in section.splitlines() if line.startswith("| `")]
        if not rows:
            continue
        name = section.split(":", 1)[0].strip()
        key = re.search(r"Key: `([^`]*)`", section)
        columns = set(re.findall(r"[a-z_0-9]+", key.group(1))) if key else set()
        for row in rows:
            columns |= set(re.findall(r"`([a-z_0-9]+)`", row.split("|")[1]))
        described[name] = columns
    return described


def test_the_station_map_lists_exactly_each_view_s_columns(station: sqlalchemy.Engine) -> None:
    described = _station_map_columns()
    assert set(described) == {
        "forecast_runs",
        "forecasts",
        "forecast_scores",
        "needs",
        "anomalies",
        "decisions",
    }
    for view, columns in described.items():
        shown = {
            name
            for (name,) in at_clock(
                station,
                "SELECT column_name FROM information_schema.columns"
                f" WHERE table_schema = 'asof' AND table_name = '{view}'",
            )
        }
        assert columns == shown, view


# Groups that each break one rule of the start-up check, and nothing else.
ONE_WRONG_RIGHT = {
    # Everything the station role has, plus one plan view.
    "test_plus_plans": "GRANT SELECT ON asof.plans TO test_plus_plans",
    "test_plus_plan_scores": "GRANT SELECT ON asof.plan_scores TO test_plus_plan_scores",
    # Everything the station role has, plus USAGE on the raw tables' schema.
    "test_plus_agent": "GRANT USAGE ON SCHEMA agent TO test_plus_agent",
    # Everything the station role has but the need list.
    "test_minus_needs": "REVOKE SELECT ON asof.needs FROM test_minus_needs",
}


def _group_like_the_station_role_but(migrator: sqlalchemy.Engine, name: str) -> str:
    """A group with the station role's rights, then the one change ONE_WRONG_RIGHT names."""
    with migrator.begin() as connection:
        connection.execute(sqlalchemy.text(f"DROP ROLE IF EXISTS {name}"))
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
        ("llm_asof_ro", True),
        ("llm_ro", True),
        *((name, True) for name in ONE_WRONG_RIGHT),
    ],
)
async def test_the_job_refuses_to_start_on_a_query_login_that_can_read_the_plan_views(
    migrator: sqlalchemy.Engine, group: str, *, too_wide: bool
) -> None:
    if group in ONE_WRONG_RIGHT:
        group = _group_like_the_station_role_but(migrator, group)
    engine = sql.make_query_engine(make_login(migrator, f"test_start_{group}", group))
    try:
        if too_wide:
            with pytest.raises(login.QueryLoginTooWide):
                await login.check_query_login(engine)
        else:
            await login.check_query_login(engine)
    finally:
        await engine.dispose()


def _check_logins() -> types.ModuleType:
    """scripts/check_logins.py, which is a script, not a package module."""
    spec = importlib.util.spec_from_file_location("check_logins", REPO / "scripts/check_logins.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(("group", "station_like"), [(STATION_ROLE, True), ("llm_asof_ro", False)])
def test_check_logins_passes_the_station_login_and_fails_a_login_that_reads_the_plan_views(
    migrator: sqlalchemy.Engine, group: str, *, station_like: bool
) -> None:
    check_logins = _check_logins()
    url = sqlalchemy.make_url(make_login(migrator, "llm_station", group))
    with psycopg.connect(
        url.set(drivername="postgresql").render_as_string(hide_password=False)
    ) as login:
        check_logins.set_defaults(login)
    with psycopg.connect(
        url.set(drivername="postgresql").render_as_string(hide_password=False)
    ) as login:
        results = dict(
            check_logins.asof_checks(login, "llm_station", STATION_ROLE, check_logins.PLAN_VIEWS)
        )

    # This database has no reading in the last day, so that one check can't pass here.
    del results["llm_station reads asof.station_status_15min up to the clock and not past it"]
    plan_checks = {f"llm_station is refused {view}" for view in check_logins.PLAN_VIEWS}
    assert plan_checks <= set(results)
    assert all(results[name] == station_like for name in plan_checks)
    assert results["llm_station is a member of llm_asof_station_ro only, with no admin flag"] == (
        station_like
    )
    others = (
        set(results)
        - plan_checks
        - {"llm_station is a member of llm_asof_station_ro only, with no admin flag"}
    )
    assert all(results[name] for name in others), results


def _all_map_examples() -> dict[str, list[str]]:
    """Every SQL example in the three maps, by map."""
    maps = {
        "hourly": HOURLY_MAP,
        "station": STATION_MAP,
        "nightly": _map("agent", "table_map_agent.md"),
    }
    return {name: re.findall(r"```sql\n(.*?)```", text, re.DOTALL) for name, text in maps.items()}


@pytest.fixture
async def gated(station: sqlalchemy.Engine) -> AsyncIterator[queries.ClockedQueries]:
    """The station agent's queries, as the job makes them: the station login, schema asof."""
    engine = sql.make_query_engine(station.url.render_as_string(hide_password=False))
    yield queries.ClockedQueries(sql.QueryRunner(engine, ("asof",)), CLOCK + 3 * 24 * HOUR)
    await engine.dispose()


async def _through_the_gate(gated: queries.ClockedQueries, query: str) -> sql.QueryResult:
    return await gated.run(gated.prepare(query))


async def test_every_station_and_hourly_map_example_passes_the_gate_as_the_station_login(
    gated: queries.ClockedQueries,
) -> None:
    examples = _all_map_examples()
    assert examples["station"]
    assert examples["hourly"]
    for example in examples["station"] + examples["hourly"]:
        await _through_the_gate(gated, example)


@pytest.mark.parametrize(
    "query",
    [
        "select * from plans",
        "select * from asof.plans",
        "select * from plan_curves",
        "select n.* from needs n join asof.plan_scores s on true",
        "select * from needs where exists (select 1 from plans)",
        "with p as (select * from plans) select * from p",
        # A CTE named after a view it may not read: its own body would read that view.
        "with plans as (select * from plans) select * from plans",
        # A schema the runner isn't fenced to, even one whose table the login can't read.
        "select * from agent.decisions",
        "select * from public.station_hourly",
        "select * from no_such_table",
    ],
)
async def test_a_relation_off_the_runner_s_list_is_refused_before_the_database_sees_it(
    gated: queries.ClockedQueries, query: str
) -> None:
    with pytest.raises(statement.Refused) as refused:
        await _through_the_gate(gated, query)
    assert str(refused.value).endswith(statement.NOT_IN_MAP.format(what="").strip())
    assert "permission" not in str(refused.value)


async def test_a_cte_reads_under_its_own_name_and_the_runner_still_sets_the_clock_itself(
    gated: queries.ClockedQueries,
) -> None:
    # The runner's own set_config calls (clock, search path, limits) never pass the
    # agent's gate: without the clock, any asof view would fail.
    result = await _through_the_gate(
        gated, "with listed_plans as (select * from decisions) select count(*) from listed_plans"
    )
    assert result.rows == [[1]]


@pytest.mark.parametrize(
    "query",
    [
        "select table_to_xml('pg_views', true, false, '')::text",
        "select table_to_xml('asof.plans', true, false, '')::text",
        "select database_to_xml(true, false, '')::text",
    ],
)
async def test_no_xml_function_shows_the_station_login_a_view_body_or_a_name(
    gated: queries.ClockedQueries, query: str
) -> None:
    with pytest.raises(statement.Refused, match="isn't available"):
        await _through_the_gate(gated, query)


async def test_an_unreachable_database_is_a_retry_message_even_for_the_first_query() -> None:
    # Nothing listens on port 1: the catalog read that comes first fails to connect.
    engine = sql.make_query_engine("postgresql+psycopg://nobody:x@127.0.0.1:1/none")
    try:
        gated = queries.ClockedQueries(sql.QueryRunner(engine, ("asof",)), CLOCK)
        with pytest.raises(sql.QueryFailed, match="could not be reached"):
            await _through_the_gate(gated, "select 1 from needs")
    finally:
        await engine.dispose()
