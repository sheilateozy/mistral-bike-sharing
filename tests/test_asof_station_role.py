"""The station agent's role: exactly the asof views its two table maps describe, nothing more.

The hourly job's LLM must never be able to tell a live run from a replay. Schema
`asof` also serves nightly replays, whose `plans` views show the run set, so the
station agent reads through its own role, `llm_asof_station_ro`, granted view by
view. Every test here runs as a password login that is a member of that role
only, on a database set up like live (no superuser).
"""

import datetime
import importlib.resources
import re
import uuid
from collections.abc import Iterator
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
