"""The plan review end to end on a tiny database: brief, run, and what gets saved."""

import datetime
import decimal
import secrets
import uuid
from collections.abc import AsyncIterator, Sequence
from typing import Any

import pytest
import sqlalchemy
import sqlalchemy.ext.asyncio

from tests.review.fakes import ListedSearch, ScriptedModel, call, pages, says
from tests.test_agent_tables import forecast, forecast_run, forecast_score, plan, plan_score, save
from tests.test_hourly_views import day, station_hour
from tests.test_hourly_views import forecast as weather_forecast
from velib.agent import tables
from velib.agent.review import model, sql
from velib.agent.review.plan_review import facts, run
from velib.models import (
    CalendarDay,
    Station,
    StationFacts,
    StationHour,
    StationNeighbour,
    StationStatus,
    WeatherForecast,
)

type SessionFactory = sqlalchemy.ext.asyncio.async_sessionmaker[sqlalchemy.ext.asyncio.AsyncSession]

UTC = datetime.UTC
GODARD = 213688169  # the station under review
LANCRY = 11  # its neighbour, shut at the run time
FAR = 12  # a station that needs no review
TONIGHT = uuid.UUID(int=2)
LAST_WEEK = uuid.UUID(int=3)
AS_OF = datetime.datetime(2026, 12, 12, 0, 30, tzinfo=UTC)
WEEK = datetime.timedelta(days=7)
T0 = datetime.datetime(2026, 12, 12, 0, 31, tzinfo=UTC)


def station(station_id: int, name: str) -> dict:
    """A `stations` row."""
    return {
        "station_id": station_id,
        "station_code": str(station_id),
        "name": name,
        "latitude": 48.87,
        "longitude": 2.36,
        "capacity": 25,
        "listed_at": AS_OF - WEEK,
    }


def check(station_id: int, ts: datetime.datetime, *, is_open: bool) -> dict:
    """A 15-minute status row: open, or flagged as not renting."""
    return {
        "station_id": station_id,
        "ts": ts,
        "reading_at": ts,
        "bikes": 5,
        "docks": 20,
        "mechanical": 3,
        "ebikes": 2,
        "is_installed": True,
        "is_renting": is_open,
        "is_returning": True,
        "last_reported": ts,
        "is_dead": False,
        "readings_got": 15,
        "readings_empty": 0,
        "readings_full": 0,
    }


def weather_hour(fetched_at: datetime.datetime, **values: object) -> list[dict]:
    """The four forecast steps of the hour from 06:00 to 07:00 in Paris on 12 December."""
    return [
        weather_forecast(
            fetched_at, 0, datetime.datetime(2026, 12, 12, 5, minute, tzinfo=UTC), **values
        )
        for minute in (15, 30, 45)
    ] + [weather_forecast(fetched_at, 0, datetime.datetime(2026, 12, 12, 6, tzinfo=UTC), **values)]


@pytest.fixture
async def night(session_factory: SessionFactory) -> None:
    """One station to review tonight, with a shut neighbour and one scored night a week ago."""
    last_week = AS_OF - WEEK
    hour = datetime.datetime(2026, 12, 12, 6, tzinfo=UTC)  # ends 07:00 in Paris
    await save(session_factory, Station, [station(GODARD, "Godard"), station(LANCRY, "Lancry")])
    await save(session_factory, Station, [station(FAR, "Far away")])
    await save(
        session_factory,
        StationFacts,
        [{"station_id": GODARD, "area_code": "75110", "area_name": "Paris 10e Arrondissement"}],
    )
    await save(
        session_factory,
        StationNeighbour,
        [{"station_id": GODARD, "neighbour_id": LANCRY, "distance_m": 120.0}],
    )
    await save(
        session_factory,
        StationStatus,
        [
            check(LANCRY, last_week, is_open=False),
            check(LANCRY, AS_OF - datetime.timedelta(hours=2), is_open=True),
            check(LANCRY, AS_OF - datetime.timedelta(minutes=15), is_open=False),
            check(LANCRY, AS_OF, is_open=False),
            # Stamped after the run time: the brief must not see that it reopened.
            check(LANCRY, AS_OF + datetime.timedelta(minutes=15), is_open=True),
        ],
    )
    await save(
        session_factory,
        CalendarDay,
        [day(datetime.date(2026, 12, 5), "saturday"), day(datetime.date(2026, 12, 12), "saturday")],
    )
    await save(
        session_factory,
        WeatherForecast,
        [
            *weather_hour(AS_OF - datetime.timedelta(minutes=40), weather_code=61),
            # Fetched after the run time: its storm must not reach the brief.
            *weather_hour(AS_OF + datetime.timedelta(minutes=20), weather_code=95),
        ],
    )
    await save(
        session_factory,
        StationHour,
        [station_hour(GODARD, datetime.datetime(2026, 12, 5, 7, tzinfo=UTC))],
    )
    await save(
        session_factory,
        tables.ForecastRun,
        [forecast_run(), forecast_run(forecast_run_id=uuid.UUID(int=5), as_of=last_week)],
    )
    await save(
        session_factory,
        tables.Forecast,
        [
            forecast(target=target, target_ts=hour, level=decimal.Decimal(level), value=value)
            for target in ("pickups", "returns")
            for level, value in (("0.10", 2.0), ("0.50", 7.25), ("0.90", 11.0))
        ],
    )
    await save(
        session_factory,
        tables.ForecastScore,
        [
            forecast_score(
                forecast_run_id=uuid.UUID(int=5),
                as_of=last_week,
                target_ts=datetime.datetime(2026, 12, 5, 7, tzinfo=UTC),
                hours_ahead=7,
                actual=18.0,
                middle=15.0,
                error=-3.0,
            )
        ],
    )
    await save(
        session_factory,
        tables.Plan,
        [
            plan(),
            plan(station_id=FAR, station_state="shut", draft_rule="shut", review="not_needed"),
            plan(
                plan_run_id=LAST_WEEK,
                as_of=last_week,
                plan_date=datetime.date(2026, 12, 5),
                forecast_run_id=uuid.UUID(int=5),
                review="kept",
                final_move=-20,
            ),
        ],
    )
    await save(
        session_factory,
        tables.PlanScore,
        [
            plan_score(plan_run_id=LAST_WEEK, plan_date=datetime.date(2026, 12, 5)),
            plan_score(
                plan_run_id=LAST_WEEK,
                plan_date=datetime.date(2026, 12, 5),
                which="perfect",
                start_count=9,
                turned_away=30.0,
            ),
        ],
    )


async def review(
    scripted: ScriptedModel,
    engine: sqlalchemy.ext.asyncio.AsyncEngine,
    query_engine: sqlalchemy.ext.asyncio.AsyncEngine,
) -> run.ReviewSummary:
    """Review tonight's plan run with `scripted` as the model."""
    return await run.review_plan_run(
        TONIGHT,
        engine=engine,
        model=scripted,
        queries=sql.QueryRunner(query_engine, ("public", tables.SCHEMA)),
        search=ListedSearch(pages("Rien à signaler"), pages("Rien à signaler")),
        clock=lambda: T0,
        new_run_id=lambda: uuid.UUID(int=77),
    )


async def rows(
    session_factory: SessionFactory, table: type, *where: sqlalchemy.ColumnElement[bool]
) -> list:
    """The rows of `table` that match `where`."""
    async with session_factory() as session:
        return list((await session.scalars(sqlalchemy.select(table).where(*where))).all())


SEARCH = call("web_search", "c1", query="manifestation Paris 12 décembre", objective="Any march.")
QUERY = call(
    "query_data",
    "c2",
    query="select count(*) as plans from plans where station_id = 213688169 limit 1",
    explanation="How many plans does this station have?",
)
KEEP = call(
    "submit_decision",
    "c3",
    decision="keep",
    reason="Nothing is announced near this station [w1]. The draft stands.",
)


@pytest.mark.usefixtures("night")
async def test_a_kept_draft_is_published_with_the_whole_run_saved(
    engine: sqlalchemy.ext.asyncio.AsyncEngine,
    query_engine: sqlalchemy.ext.asyncio.AsyncEngine,
    session_factory: SessionFactory,
) -> None:
    scripted = ScriptedModel(says(SEARCH), says(QUERY), says(KEEP))

    summary = await review(scripted, engine, query_engine)

    assert (summary.kept, summary.changed, summary.not_reviewed) == (1, 0, 0)
    assert summary.unpublished == []
    assert summary.cost_usd == pytest.approx(
        3 * (900 * 0.70 + 100 * 0.07 + 50 * 2.10) / 1e6 + 0.007
    )
    # Only the pending station got a run; the shut one was left alone.
    assert len(scripted.seen) == 3
    (far,) = await rows(session_factory, tables.Plan, tables.Plan.station_id == FAR)
    assert (far.review, far.agent_run_id) == ("not_needed", None)

    (published,) = await rows(
        session_factory,
        tables.Plan,
        tables.Plan.plan_run_id == TONIGHT,
        tables.Plan.station_id == GODARD,
    )
    assert (published.review, published.final_move) == ("kept", -20)
    assert published.reason == "Nothing is announced near this station [w1]. The draft stands."
    assert (published.agent_run_id, published.published_at) == (uuid.UUID(int=77), T0)

    (saved,) = await rows(session_factory, tables.AgentRun)
    assert (saved.plan_run_id, saved.station_id, saved.run_kind) == (TONIGHT, GODARD, "live")
    assert saved.task == "plan_review"
    assert (saved.status, saved.decision, saved.move, saved.turns) == ("ok", "keep", None, 3)
    assert (saved.input_tokens, saved.output_tokens) == (3000, 150)
    assert [message["role"] for message in saved.messages] == [
        "system",
        "user",
        "assistant",
        "tool",
        "assistant",
        "tool",
        "assistant",
        "tool",
    ]
    calls = await rows(session_factory, tables.ToolCall)
    assert [(each.seq, each.tool, each.result_id, each.ok) for each in calls] == [
        (1, "web_search", None, True),
        (2, "query_data", "q1", True),
        (3, "submit_decision", None, True),
    ]
    # The model's SQL read the agent's own table through its read-only runner.
    assert calls[1].result["rows"] == [[2]]
    assert calls[1].explanation == "How many plans does this station have?"


@pytest.mark.usefixtures("night")
async def test_the_brief_holds_the_stations_facts_and_nothing_stamped_after_the_run_time(
    engine: sqlalchemy.ext.asyncio.AsyncEngine,
    query_engine: sqlalchemy.ext.asyncio.AsyncEngine,
) -> None:
    scripted = ScriptedModel(says(SEARCH), says(KEEP))

    await review(scripted, engine, query_engine)

    brief_text = scripted.seen[0][1]["content"]
    assert "Run time: timestamptz '2026-12-12 00:30+00' (01:30 in Paris)" in brief_text
    assert "Godard (station_id 213688169), in Paris 10e Arrondissement" in brief_text
    assert "Docks: 25. Bikes at 01:30: 23." in brief_text
    # The neighbour is shut at the run time, since the check at 00:15, whatever came later.
    assert "| 11 | Lancry | 120 | shut |" in brief_text
    assert "| 11 | Lancry | 120 | 2026-12-12 00:15+00 |" in brief_text
    # The weather fetched before the run time, not the storm fetched after it.
    assert "| 06:00 | slight rain | 0.0 | 10.0 | 10 |" in brief_text
    assert "thunderstorm" not in brief_text
    assert "| 06:00 | 2.0 | 7.2 | 11.0 | 2.0 | 7.2 | 11.0 |" in brief_text
    assert "Draft move: -20 (take 20 bikes away)." in brief_text
    # The track record: last Saturday, its forecast, its plan, and what the closure did.
    assert "| 2026-12-05 | 18.0 | 12.0 | 13 | 15.0 | none saved |" in brief_text
    assert (
        "Pick-ups, 1 hours scored: 18.0 an hour happened, 15.0 an hour were forecast." in brief_text
    )
    assert "The plan for 2026-12-05 (review: kept, final move -20)" in brief_text
    assert (
        "1 station-night over 1 night with a shut station within 300 m: 0 fine with the draft, "
        "0 needed fewer bikes, 1 needed more bikes."
    ) in brief_text


@pytest.mark.usefixtures("night")
async def test_a_change_publishes_the_models_move(
    engine: sqlalchemy.ext.asyncio.AsyncEngine,
    query_engine: sqlalchemy.ext.asyncio.AsyncEngine,
    session_factory: SessionFactory,
) -> None:
    change = call(
        "submit_decision",
        "c2",
        decision="change",
        move=-22,
        reason="A march passes this station tomorrow [w1]. I take 22 away, which leaves 1.",
    )

    summary = await review(ScriptedModel(says(SEARCH), says(change)), engine, query_engine)

    (published,) = await rows(
        session_factory,
        tables.Plan,
        tables.Plan.plan_run_id == TONIGHT,
        tables.Plan.station_id == GODARD,
    )
    assert summary.changed == 1
    assert (published.review, published.final_move) == ("changed", -22)
    (saved,) = await rows(session_factory, tables.AgentRun)
    assert (saved.decision, saved.move) == ("change", -22)


@pytest.mark.usefixtures("night")
async def test_a_run_that_fails_publishes_the_draft_as_not_reviewed(
    engine: sqlalchemy.ext.asyncio.AsyncEngine,
    query_engine: sqlalchemy.ext.asyncio.AsyncEngine,
    session_factory: SessionFactory,
) -> None:
    failing = ScriptedModel(says(SEARCH), model.ModelCallFailed("Mistral answered 500: down"))

    summary = await review(failing, engine, query_engine)

    (published,) = await rows(
        session_factory,
        tables.Plan,
        tables.Plan.plan_run_id == TONIGHT,
        tables.Plan.station_id == GODARD,
    )
    assert (summary.kept, summary.not_reviewed) == (0, 1)
    assert (published.review, published.final_move) == ("not_reviewed", -20)
    assert published.reason == run.NOT_REVIEWED_REASON
    (saved,) = await rows(session_factory, tables.AgentRun)
    assert (saved.status, saved.decision, saved.turns) == ("failed", None, 1)
    assert saved.error == "Mistral answered 500: down"
    # What the run did before it failed is still saved.
    assert [each.tool for each in await rows(session_factory, tables.ToolCall)] == ["web_search"]


@pytest.mark.usefixtures("night")
async def test_a_station_whose_brief_cannot_be_built_is_published_as_not_reviewed(
    engine: sqlalchemy.ext.asyncio.AsyncEngine,
    query_engine: sqlalchemy.ext.asyncio.AsyncEngine,
    session_factory: SessionFactory,
) -> None:
    async with session_factory() as session, session.begin():
        await session.execute(
            sqlalchemy.delete(CalendarDay).where(CalendarDay.day == datetime.date(2026, 12, 12))
        )
    scripted = ScriptedModel(says(KEEP))

    summary = await review(scripted, engine, query_engine)

    assert summary.not_reviewed == 1
    assert scripted.seen == []
    (saved,) = await rows(session_factory, tables.AgentRun)
    assert saved.error == "No brief could be built: the calendar has no row for 2026-12-12."


# --- The track-record rule: what a past closure night says about a draft ---


def label(draft: tuple[int, float], best: tuple[int, float]) -> str:
    """The label for a draft and a best plan, each a start count and its riders turned away."""
    return facts.closure_label(
        draft_start=draft[0],
        draft_turned_away=draft[1],
        best_start=best[0],
        best_turned_away=best[1],
    )


def test_a_draft_within_one_rider_of_the_best_plan_is_fine() -> None:
    assert label((10, 5.0), (14, 4.0)) == "fine"
    assert label((10, 3.5), (14, 4.0)) == "fine"  # the draft did better: still fine


def test_a_draft_more_than_one_rider_off_needed_more_or_fewer_bikes() -> None:
    assert label((10, 5.1), (14, 4.0)) == "more"
    assert label((10, 9.0), (4, 2.0)) == "fewer"


def test_closure_nights_are_counted_by_label_and_by_night() -> None:
    saturday, sunday = datetime.date(2026, 11, 21), datetime.date(2026, 11, 22)

    record = facts.closure_record(
        [(saturday, "fine"), (saturday, "fewer"), (sunday, "fine"), (sunday, "more")]
    )

    assert record is not None
    assert (record.nights, record.stations) == (2, 4)
    assert (record.fine, record.fewer, record.more) == (2, 1, 1)


def test_no_closure_night_gives_no_record() -> None:
    assert facts.closure_record([]) is None


class PublishedMeanwhile(ScriptedModel):
    """A model during whose first call another process publishes the station."""

    def __init__(self, session_factory: SessionFactory, *replies: model.ModelReply) -> None:
        super().__init__(*replies)
        self._sessions = session_factory

    async def complete(
        self, messages: Sequence[dict[str, Any]], tools: Sequence[dict[str, Any]], cache_key: str
    ) -> model.ModelReply:
        """Publish the station as another process would, then answer as scripted."""
        if not self.seen:
            async with self._sessions() as session, session.begin():
                await session.execute(
                    sqlalchemy.update(tables.Plan)
                    .where(tables.Plan.plan_run_id == TONIGHT, tables.Plan.station_id == GODARD)
                    .values(review="kept", final_move=-20, reason="Published elsewhere.")
                )
        return await super().complete(messages, tools, cache_key)


@pytest.mark.usefixtures("night")
async def test_a_station_someone_else_published_meanwhile_is_left_as_they_published_it(
    engine: sqlalchemy.ext.asyncio.AsyncEngine,
    query_engine: sqlalchemy.ext.asyncio.AsyncEngine,
    session_factory: SessionFactory,
) -> None:
    scripted = PublishedMeanwhile(session_factory, says(SEARCH), says(KEEP))

    summary = await review(scripted, engine, query_engine)

    assert summary.already_published == [GODARD]
    assert (summary.kept, summary.not_reviewed, summary.unpublished) == (0, 0, [])
    (published,) = await rows(
        session_factory,
        tables.Plan,
        tables.Plan.plan_run_id == TONIGHT,
        tables.Plan.station_id == GODARD,
    )
    assert (published.reason, published.agent_run_id) == ("Published elsewhere.", None)
    assert await rows(session_factory, tables.AgentRun) == []


@pytest.mark.usefixtures("night")
async def test_the_models_queries_read_now_as_the_plans_run_time(
    engine: sqlalchemy.ext.asyncio.AsyncEngine,
    query_engine: sqlalchemy.ext.asyncio.AsyncEngine,
    session_factory: SessionFactory,
) -> None:
    what_time = call(
        "query_data", "c2", query="select now(), current_date", explanation="What time is it?"
    )

    await review(ScriptedModel(says(SEARCH), says(what_time), says(KEEP)), engine, query_engine)

    (asked,) = await rows(session_factory, tables.ToolCall, tables.ToolCall.tool == "query_data")
    # The plan's clock, 12 December 00:30 UTC, not the day the test runs.
    assert asked.result["rows"] == [["2026-12-12T00:30:00+00:00", "2026-12-12"]]
    assert asked.arguments["query"] == "select now(), current_date"
    assert asked.result["query_as_run"] == (
        "select ('2026-12-12 00:30:00+00'::timestamptz), ('2026-12-12'::date)"
    )


@pytest.fixture
async def replay_engine(database_url: str) -> AsyncIterator[sqlalchemy.ext.asyncio.AsyncEngine]:
    """The engine `query_data` uses in a replay: a login in `llm_asof_ro` and nothing else."""
    owner = sqlalchemy.create_engine(database_url)
    password = secrets.token_hex(16)
    with owner.begin() as connection:
        connection.execute(sqlalchemy.text("DROP ROLE IF EXISTS review_replay_login"))
        connection.execute(
            sqlalchemy.text(
                f"CREATE ROLE review_replay_login LOGIN PASSWORD '{password}' IN ROLE llm_asof_ro"
            )
        )
    url = owner.url.set(username="review_replay_login", password=password)
    engine = sql.make_query_engine(url.render_as_string(hide_password=False))
    yield engine
    await engine.dispose()
    with owner.begin() as connection:
        connection.execute(sqlalchemy.text("DROP ROLE review_replay_login"))
    owner.dispose()


@pytest.mark.usefixtures("night")
async def test_a_review_through_the_replay_login_reads_nothing_after_the_plans_clock(
    engine: sqlalchemy.ext.asyncio.AsyncEngine,
    query_engine: sqlalchemy.ext.asyncio.AsyncEngine,
    replay_engine: sqlalchemy.ext.asyncio.AsyncEngine,
    session_factory: SessionFactory,
) -> None:
    """The same review, with the live login and then with the replay login and schema asof."""
    newest = call(
        "query_data",
        "c2",
        query="select max(ts) from station_status_15min where station_id = 11",
        explanation="The newest check of the shut neighbour.",
    )
    answers = []
    for login, schemas in ((query_engine, ("public", tables.SCHEMA)), (replay_engine, ("asof",))):
        await run.review_plan_run(
            TONIGHT,
            engine=engine,
            model=ScriptedModel(says(SEARCH), says(newest), says(KEEP)),
            queries=sql.QueryRunner(login, schemas),
            search=ListedSearch(pages("Rien à signaler"), pages("Rien à signaler")),
            clock=lambda: T0,
            new_run_id=uuid.uuid4,
        )
        (asked,) = await rows(
            session_factory,
            tables.ToolCall,
            tables.ToolCall.tool == "query_data",
            tables.ToolCall.agent_run_id.not_in([answer.agent_run_id for answer in answers]),
        )
        answers.append(asked)
        async with session_factory() as session:
            await session.execute(
                sqlalchemy.update(tables.Plan)
                .where(tables.Plan.plan_run_id == TONIGHT)
                .values(review="pending", final_move=None, published_at=None, agent_run_id=None)
            )
            await session.commit()

    live, replay = (answer.result["rows"] for answer in answers)
    # The live login reads the check stamped 15 minutes after the plan's clock; the replay can't.
    assert live == [["2026-12-12T00:45:00+00:00"]]
    assert replay == [["2026-12-12T00:30:00+00:00"]]
