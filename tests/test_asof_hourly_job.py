"""The hourly job's rows through schema `asof`: one run set per clock, cut at the clock, no run kind."""

import datetime
import decimal
import re
import uuid
from collections.abc import Sequence
from typing import Any

import sqlalchemy
import sqlalchemy.ext.asyncio

from tests.agent_rows import calendar_day, station_status
from tests.review.station.factories import anomaly_facts
from velib.agent.job.__main__ import LLM_SCHEMAS
from velib.agent.review import sql, statement
from velib.agent.review.station.prompt import system_prompt
from velib.agent.tables import (
    AgentHour,
    Anomaly,
    Forecast,
    ForecastRun,
    ForecastScore,
    Need,
    StationDecision,
)
from velib.models import Base, CalendarDay, Flow, StationStatus

# ruff: noqa: S608 - every statement here is built from view names and times in this file

UTC = datetime.UTC
HOUR = datetime.timedelta(hours=1)
CLOCK = datetime.datetime(2026, 12, 12, 14, tzinfo=UTC)
# What no view may show: which run set a row came from, its ids, and wall-clock times.
HIDDEN = {"hour_id", "run_kind", "label", "agent_run_id", "saved_at"}
# A forecast run's details that differ between a live run and a back-filled one.
RUN_DETAILS = {"forecast_runs": {"model", "settings", "started_at", "finished_at"}}
TELLS = HIDDEN | RUN_DETAILS["forecast_runs"]
NEW_VIEWS = {"needs": Need, "anomalies": Anomaly, "decisions": StationDecision}
FORECAST_VIEWS = {
    "forecast_runs": ForecastRun,
    "forecasts": Forecast,
    "forecast_scores": ForecastScore,
}

type Row = dict[str, Any]


async def insert(
    engine: sqlalchemy.ext.asyncio.AsyncEngine, model: type[Base], rows: Sequence[Row]
) -> None:
    """Insert `rows` into `model`'s table."""
    async with engine.begin() as connection:
        await connection.execute(sqlalchemy.insert(model), list(rows))


async def at_clock(
    engine: sqlalchemy.ext.asyncio.AsyncEngine, query: str, clock: datetime.datetime = CLOCK
) -> list[tuple[Any, ...]]:
    """The rows `query` gives with the clock set to `clock`, as the backend sets it."""
    async with engine.begin() as connection:
        await connection.execute(
            sqlalchemy.text("SELECT set_config('velib.as_of', :clock, true)"),
            {"clock": clock.isoformat()},
        )
        return [tuple(row) for row in await connection.execute(sqlalchemy.text(query))]


def forecast_run(number: int, **changed: object) -> Row:
    """A finished live baseline run at the clock."""
    return {
        "forecast_run_id": uuid.UUID(int=number),
        "source": "baseline",
        "model": f"model {number}",
        "settings": {},
        "as_of": CLOCK,
        "run_kind": "live",
        "label": None,
        "started_at": CLOCK + datetime.timedelta(minutes=5),
        "finished_at": CLOCK + datetime.timedelta(minutes=6),
        "status": "ok",
    } | changed


def forecast(run: Row, value: float) -> Row:
    """The middle forecast of station 1's pick-ups an hour after the run's clock."""
    return {
        "forecast_run_id": run["forecast_run_id"],
        "source": run["source"],
        "as_of": run["as_of"],
        "run_kind": run["run_kind"],
        "station_id": 1,
        "target": "pickups",
        "target_ts": run["as_of"] + HOUR,
        "hours_ahead": 1,
        "level": decimal.Decimal("0.50"),
        "value": value,
    }


def hour(number: int, clock: datetime.datetime, **changed: object) -> Row:
    """A finished live hour of the job at `clock`."""
    return {
        "hour_id": uuid.UUID(int=100 + number),
        "clock": clock,
        "run_kind": "live",
        "label": None,
        "status": "ok",
        "why": None,
        "forecast_run_id": None,
        "started_at": clock + datetime.timedelta(minutes=9),
        "finished_at": clock + datetime.timedelta(minutes=14),
    } | changed


def need(of_hour: Row, station_id: int) -> Row:
    """A listed station of `of_hour`'s need list."""
    return {
        "hour_id": of_hour["hour_id"],
        "clock": of_hour["clock"],
        "station_id": station_id,
        "status": "listed",
        "rank": 1,
        "name": f"Station {station_id}",
        "bikes_now": 1,
        "docks": 20,
        "direction": "add_bikes",
        "bikes_needed": 5,
        "by_when": "now",
        "deadline_ts": of_hour["clock"],
        "chance": 0.5,
        "riders_expected": 4.0,
        "steps": [],
        "state": {},
        "threshold": decimal.Decimal("0.30"),
        "sizing_rule": "rule",
    }


def anomaly(of_hour: Row, station_id: int, run_id: uuid.UUID) -> Row:
    """A quiet station of `of_hour`, sent to the agent."""
    return {
        "hour_id": of_hour["hour_id"],
        "clock": of_hour["clock"],
        "station_id": station_id,
        "kind": "quiet",
        "forecast_run_id": run_id,
        "trips_real": 0,
        "trips_bottom": 4.0,
        "trips_middle": 9.0,
        "trips_top": 15.0,
        "pickups_real": 0,
        "pickups_bottom": 2.0,
        "pickups_middle": 4.5,
        "pickups_top": 8.0,
        "outcome": "sent",
        "explained": None,
    }


def decision(of_hour: Row, station_id: int) -> Row:
    """Code's move for a station of `of_hour`, saved because the agent failed."""
    return {
        "hour_id": of_hour["hour_id"],
        "clock": of_hour["clock"],
        "station_id": station_id,
        "source": "fallback",
        "agent_run_id": None,
        "on_need_list": True,
        "anomaly_fired": False,
        "decision": None,
        "direction": "add_bikes",
        "bikes_needed": 5,
        "by_when": "now",
        "deadline_ts": of_hour["clock"],
        "reason": None,
        "reports": [],
        "saved_at": of_hour["clock"] + datetime.timedelta(minutes=12),
    }


async def save_hours(engine: sqlalchemy.ext.asyncio.AsyncEngine, hours: Sequence[Row]) -> None:
    """Save `hours`, each with one need, one anomaly and one decision for station `hour_id - 100`."""
    await insert(engine, ForecastRun, [forecast_run(1)])
    await insert(engine, AgentHour, hours)
    for model, make in ((Need, need), (StationDecision, decision)):
        await insert(engine, model, [make(row, row["hour_id"].int - 100) for row in hours])
    await insert(
        engine, Anomaly, [anomaly(row, row["hour_id"].int - 100, uuid.UUID(int=1)) for row in hours]
    )


async def stations_seen(engine: sqlalchemy.ext.asyncio.AsyncEngine, view: str) -> list[int]:
    """The station ids `asof.<view>` gives at the clock; each test station names its hour."""
    return [
        row[0] for row in await at_clock(engine, f"SELECT station_id FROM asof.{view} ORDER BY 1")
    ]


async def test_lists_show_up_to_the_clock_and_decisions_only_before_it(
    engine: sqlalchemy.ext.asyncio.AsyncEngine,
) -> None:
    await save_hours(engine, [hour(1, CLOCK - HOUR), hour(2, CLOCK), hour(3, CLOCK + HOUR)])

    assert await stations_seen(engine, "needs") == [1, 2]
    assert await stations_seen(engine, "anomalies") == [1, 2]
    # The clock's own decisions are still being made while a run looks.
    assert await stations_seen(engine, "decisions") == [1]


async def test_a_clock_with_a_live_and_a_replay_set_shows_only_the_live_one(
    engine: sqlalchemy.ext.asyncio.AsyncEngine,
) -> None:
    earlier = CLOCK - HOUR
    await save_hours(
        engine,
        [
            hour(1, earlier, run_kind="replay", label="set1", started_at=CLOCK + 9 * HOUR),
            hour(2, earlier),
            hour(3, earlier, run_kind="replay", label="set2", started_at=CLOCK + 8 * HOUR),
        ],
    )

    for view in NEW_VIEWS:
        assert await stations_seen(engine, view) == [2], view


async def test_with_only_replay_sets_the_newest_one_shows(
    engine: sqlalchemy.ext.asyncio.AsyncEngine,
) -> None:
    earlier = CLOCK - HOUR
    await save_hours(
        engine,
        [
            hour(1, earlier, run_kind="replay", label="old", started_at=CLOCK + 8 * HOUR),
            hour(2, earlier, run_kind="replay", label="new", started_at=CLOCK + 9 * HOUR),
        ],
    )

    for view in NEW_VIEWS:
        assert await stations_seen(engine, view) == [2], view


async def test_a_missed_hour_never_counts_and_a_running_one_counts_for_the_lists_only(
    engine: sqlalchemy.ext.asyncio.AsyncEngine,
) -> None:
    earlier = CLOCK - HOUR
    await save_hours(
        engine,
        [
            hour(1, earlier, status="missed"),
            hour(2, earlier, run_kind="replay", label="set1"),
            hour(3, earlier - HOUR, status="running"),
        ],
    )

    assert await stations_seen(engine, "needs") == [2, 3]
    assert await stations_seen(engine, "anomalies") == [2, 3]
    assert await stations_seen(engine, "decisions") == [2]


async def test_an_anomaly_s_verdict_shows_only_for_hours_before_the_clock(
    engine: sqlalchemy.ext.asyncio.AsyncEngine,
) -> None:
    # A live hour at the clock already explained, as a replay of that clock would find it.
    await save_hours(engine, [hour(1, CLOCK - HOUR), hour(2, CLOCK)])
    async with engine.begin() as connection:
        await connection.execute(sqlalchemy.update(Anomaly).values(explained="explained"))

    seen = await at_clock(engine, "SELECT station_id, explained FROM asof.anomalies ORDER BY 1")

    assert seen == [(1, "explained"), (2, None)]


async def view_columns(engine: sqlalchemy.ext.asyncio.AsyncEngine, relation: str) -> list[str]:
    """The column names of `relation`, in order."""
    async with engine.connect() as connection:
        found = await connection.scalars(
            sqlalchemy.text(
                "SELECT attname FROM pg_attribute WHERE attrelid = CAST(:r AS regclass)"
                " AND attnum > 0 AND NOT attisdropped ORDER BY attnum"
            ),
            {"r": relation},
        )
        return list(found)


async def test_the_views_show_every_column_but_the_run_set_its_ids_and_wall_clock_times(
    engine: sqlalchemy.ext.asyncio.AsyncEngine,
) -> None:
    for view, model in (NEW_VIEWS | FORECAST_VIEWS).items():
        shown = [
            column.name
            for column in model.__table__.columns
            if column.name not in HIDDEN | RUN_DETAILS.get(view, set())
        ]

        assert await view_columns(engine, f"asof.{view}") == shown, view


async def test_no_view_the_job_reads_shows_what_tells_a_live_run_from_a_replay(
    engine: sqlalchemy.ext.asyncio.AsyncEngine,
) -> None:
    # A replayed run's settings have another shape, it starts hours or days after its
    # clock, and its model string may differ: none of that may reach the agent.
    assert await view_columns(engine, "asof.forecast_runs") == [
        "forecast_run_id",
        "source",
        "as_of",
        "status",
    ]
    for view in NEW_VIEWS | FORECAST_VIEWS:
        assert not set(await view_columns(engine, f"asof.{view}")) & TELLS, view


async def test_a_live_forecast_run_hides_the_replays_at_the_same_clock_and_source(
    engine: sqlalchemy.ext.asyncio.AsyncEngine,
) -> None:
    runs = [
        forecast_run(1, run_kind="replay", label="set1", started_at=CLOCK + 9 * HOUR),
        forecast_run(2),
        forecast_run(3, run_kind="replay", label="set2", started_at=CLOCK + 8 * HOUR),
        # Another source at the same clock is another run to show.
        forecast_run(4, source="timestral", run_kind="replay", label="old", started_at=CLOCK),
        forecast_run(
            5, source="timestral", run_kind="replay", label="new", started_at=CLOCK + HOUR
        ),
    ]
    await insert(engine, ForecastRun, runs)
    await insert(engine, Forecast, [forecast(run, run["forecast_run_id"].int) for run in runs])
    later = CLOCK + 10 * HOUR

    shown = await at_clock(engine, "SELECT forecast_run_id FROM asof.forecast_runs", later)
    values = await at_clock(engine, "SELECT value FROM asof.forecasts ORDER BY 1", later)

    assert sorted(run.int for (run,) in shown) == [2, 5]
    assert values == [(2.0,), (5.0,)]


async def test_a_run_that_finished_ok_shows_before_a_failed_live_run_at_the_same_clock(
    engine: sqlalchemy.ext.asyncio.AsyncEngine,
) -> None:
    # The job plans on the ok run, so the agent must see that one, not the failed live row.
    runs = [
        forecast_run(1, status="failed"),
        forecast_run(2, run_kind="replay", label="set1", started_at=CLOCK + 9 * HOUR),
        forecast_run(3, run_kind="replay", label="set2", started_at=CLOCK + 8 * HOUR),
        # With no ok run at all, the live one still shows, as failed.
        forecast_run(4, source="timestral", status="failed"),
        # A live run stuck running (its pod crashed) loses to an ok replay too.
        forecast_run(5, as_of=CLOCK - HOUR, status="running"),
        forecast_run(6, as_of=CLOCK - HOUR, run_kind="replay", label="set1"),
    ]
    await insert(engine, ForecastRun, runs)
    await insert(engine, Forecast, [forecast(run, run["forecast_run_id"].int) for run in runs])
    await insert(engine, ForecastScore, [score(run) for run in runs])
    later = CLOCK + 10 * HOUR

    shown = await at_clock(engine, "SELECT forecast_run_id, status FROM asof.forecast_runs", later)
    values = await at_clock(engine, "SELECT value FROM asof.forecasts ORDER BY 1", later)
    scored = await at_clock(engine, "SELECT middle FROM asof.forecast_scores ORDER BY 1", later)

    assert sorted((run.int, status) for run, status in shown) == [
        (2, "ok"),
        (4, "failed"),
        (6, "ok"),
    ]
    assert values == [(2.0,), (4.0,), (6.0,)]
    assert scored == [(2.0,), (4.0,), (6.0,)]


def score(run: Row) -> Row:
    """A score row of `run` for the hour after its clock; its middle is the run's number."""
    return {
        "forecast_run_id": run["forecast_run_id"],
        "source": run["source"],
        "as_of": run["as_of"],
        "run_kind": run["run_kind"],
        "station_id": 1,
        "target": "pickups",
        "target_ts": run["as_of"] + HOUR,
        "hours_ahead": 1,
        "actual": 3.0,
        "middle": float(run["forecast_run_id"].int),
        "error": 0.0,
    }


async def test_scores_show_only_for_the_runs_the_forecast_views_show(
    engine: sqlalchemy.ext.asyncio.AsyncEngine,
) -> None:
    # A live run and a replay at the same clock and source: only the live one's scores show.
    runs = [
        forecast_run(1, run_kind="replay", label="set1"),
        forecast_run(2),
    ]
    await insert(engine, ForecastRun, runs)
    await insert(
        engine,
        ForecastScore,
        [
            {
                "forecast_run_id": run["forecast_run_id"],
                "source": run["source"],
                "as_of": run["as_of"],
                "run_kind": run["run_kind"],
                "station_id": 1,
                "target": "pickups",
                "target_ts": run["as_of"] + HOUR,
                "hours_ahead": 1,
                "actual": 3.0,
                "middle": float(run["forecast_run_id"].int),
                "error": 0.0,
            }
            for run in runs
        ],
    )

    shown = await at_clock(
        engine, "SELECT middle FROM asof.forecast_scores ORDER BY 1", CLOCK + 2 * HOUR
    )

    assert shown == [(2.0,)]


async def test_a_forecast_query_for_one_station_and_clock_reads_by_index(
    engine: sqlalchemy.ext.asyncio.AsyncEngine,
) -> None:
    """With months of runs, a scan of agent.forecasts would read millions of rows.

    The view is a security barrier, so the caller's WHERE reaches inside only
    because `=` on a station id and on a time is leakproof. Seq scans are priced
    out, so the plan names an index exactly when the filter got through.
    """
    query = (
        "EXPLAIN SELECT * FROM asof.forecasts"
        f" WHERE station_id = 1 AND as_of = timestamptz '{CLOCK.isoformat()}'"
    )
    async with engine.begin() as connection:
        await connection.execute(sqlalchemy.text("SET LOCAL enable_seqscan = off"))
        await connection.execute(
            sqlalchemy.text("SELECT set_config('velib.as_of', :clock, true)"),
            {"clock": CLOCK.isoformat()},
        )
        plan = "\n".join(await connection.scalars(sqlalchemy.text(query)))

    assert "Seq Scan on forecasts" not in plan, plan
    assert "ix_forecasts_" in plan, plan
    # The same `as_of = ...` also narrows the runs the view picks from, not only the forecasts.
    run_scan = plan[plan.index(" on forecast_runs") :]
    assert "as_of = '2026-12-12 14:00:00+00'" in run_scan, plan


async def test_every_sql_example_in_the_station_prompt_runs_on_the_asof_views(
    engine: sqlalchemy.ext.asyncio.AsyncEngine,
) -> None:
    # As the job runs the LLM's queries: prepared at the clock, then run with the asof
    # views only. An example naming a column a view lacks fails here.
    examples = re.findall(r"```sql\n(.*?)```", system_prompt(anomaly_facts()), re.DOTALL)
    # Every fence counts, so an example that slips out of the pattern is noticed.
    assert len(examples) == system_prompt(anomaly_facts()).count("```sql") == 5
    runner = sql.QueryRunner(engine, LLM_SCHEMAS)
    for example in examples:
        prepared = statement.prepare(example, CLOCK)
        result = await runner.run(prepared.sql, as_of=CLOCK)
        assert result.columns, example


async def test_the_floor_example_returns_the_readings_that_began_and_ended_at_the_floor(
    engine: sqlalchemy.ext.asyncio.AsyncEngine,
) -> None:
    # A floor of 2 bikes from 09:45 to 10:30 UTC; 7 bikes at every other mark of the day.
    # The 09:45 reading falls to 2 (the last good bike leaving): it began at 7, so it is
    # left out. 10:15 holds a return and a pick-up: the returned bike going out again.
    station = 213688169
    floor = {CLOCK - 4 * HOUR - datetime.timedelta(minutes=15 * k) for k in range(-2, 2)}
    marks = [CLOCK - datetime.timedelta(minutes=15 * k) for k in range(97)]
    trips = {
        CLOCK - 4 * HOUR - datetime.timedelta(minutes=15): (1, 0),
        CLOCK - 4 * HOUR + datetime.timedelta(minutes=15): (1, 1),
    }
    await insert(engine, CalendarDay, [calendar_day(CLOCK.date() - k * HOUR * 24) for k in (0, 1)])
    await insert(
        engine,
        StationStatus,
        [station_status(station, ts, bikes=2 if ts in floor else 7) for ts in marks],
    )
    flows = [
        {
            "station_id": station,
            "ts": ts,
            "pickups": trips.get(ts, (0, 0))[0],
            "returns": trips.get(ts, (0, 0))[1],
            "truck_in": 0,
            "truck_out": 0,
            "steps": 1,
        }
        for ts in marks
    ]
    await insert(engine, Flow, flows)
    prompt = system_prompt(anomaly_facts())
    (example,) = [
        block
        for block in re.findall(r"```sql\n(.*?)```", prompt, re.DOTALL)
        if "station_status_15min" in block
    ]

    result = await sql.QueryRunner(engine, LLM_SCHEMAS).run(
        statement.prepare(example, CLOCK).sql, as_of=CLOCK
    )

    assert result.columns == ["ts", "bikes", "pickups", "returns", "paris_hour"]
    # 10:00 UTC ends the hour 09:00-10:00 UTC, which starts at 10:00 in Paris (UTC+1 in
    # December, and calendar_hourly gives an hour the Paris hour it starts in): hour 10.
    # 10:15 and 10:30 UTC end slots of the next hour: Paris hour 11.
    assert [row[1:] for row in result.rows] == [[2, 0, 0, 10], [2, 1, 1, 11], [2, 0, 0, 11]]
    assert [datetime.datetime.fromisoformat(row[0]) for row in result.rows] == sorted(floor)[1:]


MINUTES_15 = datetime.timedelta(minutes=15)


async def _floor_rows(
    engine: sqlalchemy.ext.asyncio.AsyncEngine,
    bikes_at: dict[int, int],
    missing: frozenset[int] = frozenset(),
) -> list[datetime.datetime]:
    """The clocks the floor example returns when the station holds `bikes_at[k]` k marks back.

    Every other mark holds 7 bikes, from 99 marks back (before the example's window) to the
    clock; the marks in `missing` have no reading. Another station sits at 0 bikes all day, which the example must ignore.
    """
    station, other = 213688169, 213688170
    marks = {k: CLOCK - k * MINUTES_15 for k in range(100) if k not in missing}
    await insert(
        engine, CalendarDay, [calendar_day(CLOCK.date() - k * HOUR * 24) for k in (0, 1, 2)]
    )
    await insert(
        engine,
        StationStatus,
        [station_status(station, ts, bikes=bikes_at.get(k, 7)) for k, ts in marks.items()]
        + [station_status(other, ts, bikes=0) for ts in marks.values()],
    )
    await insert(
        engine,
        Flow,
        [
            {
                "station_id": one,
                "ts": ts,
                "pickups": 0,
                "returns": 0,
                "truck_in": 0,
                "truck_out": 0,
                "steps": 1,
            }
            for one in (station, other)
            for ts in marks.values()
        ],
    )
    (example,) = [
        block
        for block in re.findall(r"```sql\n(.*?)```", system_prompt(anomaly_facts()), re.DOTALL)
        if "station_status_15min" in block
    ]
    result = await sql.QueryRunner(engine, LLM_SCHEMAS).run(
        statement.prepare(example, CLOCK).sql, as_of=CLOCK
    )
    return [datetime.datetime.fromisoformat(row[0]) for row in result.rows]


async def test_the_floor_example_takes_the_first_reading_s_start_from_before_the_window(
    engine: sqlalchemy.ext.asyncio.AsyncEngine,
) -> None:
    # 2 bikes from 97 marks back (24 h 15 min) to 94 back. The first two are outside the
    # 24 hours, but 96 back starts the window's first reading (95 back) at 2, so 95 counts.
    rows = await _floor_rows(engine, {97: 2, 96: 2, 95: 2, 94: 2})

    assert rows == [CLOCK - 95 * MINUTES_15, CLOCK - 94 * MINUTES_15]


async def test_a_lower_count_just_before_the_window_does_not_set_the_floor(
    engine: sqlalchemy.ext.asyncio.AsyncEngine,
) -> None:
    # 1 bike at exactly 24 hours back (outside the window); the day's floor is 2, 20 hours back.
    rows = await _floor_rows(engine, {96: 1, 81: 2, 80: 2, 79: 2})

    assert rows == [CLOCK - 80 * MINUTES_15, CLOCK - 79 * MINUTES_15]


async def test_after_a_gap_at_the_window_s_edge_the_first_reading_has_no_start(
    engine: sqlalchemy.ext.asyncio.AsyncEngine,
) -> None:
    # No reading exactly 24 hours back; the one before it (outside the example's 24 h 15 min
    # of readings) doesn't give the window's first reading its start, so 95 back is left out.
    rows = await _floor_rows(engine, {98: 2, 97: 2, 95: 2, 94: 2}, missing=frozenset({96}))

    assert rows == [CLOCK - 94 * MINUTES_15]
