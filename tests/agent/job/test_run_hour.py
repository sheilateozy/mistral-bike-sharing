"""One whole hour of the job on a real database, with a scripted model per station.

The scene (see `scene.py`) puts FILLS on the need list only, SURGE on the anomaly
list only, BOTH on both and CALM on neither. Each station's model is scripted by
the station's name in its brief, because the runs go at the same time.
"""

import asyncio
import datetime
import types
import uuid
from typing import Any

import pytest
import sqlalchemy
import sqlalchemy.ext.asyncio
import structlog

from tests.agent.job import scene
from tests.agent.job.scripted_models import StationModels
from tests.agent.station_agent.fakes import ListedSearch, pages
from tests.support.agent_rows import save, station_hour, utc
from velib.agent import tables
from velib.agent.job import run_hour
from velib.agent.job.choose_stations import riders_turned_away
from velib.agent.job.setup import settings
from velib.agent.station_agent.prompts.system_message import PROMPT_VERSION
from velib.agent.station_agent.station_task import StationTask
from velib.agent.station_agent.tools import run_sql
from velib.shared.database_tables import StationHour

type Sessions = sqlalchemy.ext.asyncio.async_sessionmaker[sqlalchemy.ext.asyncio.AsyncSession]

REPLAY = run_hour.RunSet(tables.RunKind.REPLAY, "job-test")
NOW = scene.CLOCK + datetime.timedelta(minutes=10)


async def _hour(
    session_factory: Sessions,
    engine: sqlalchemy.ext.asyncio.AsyncEngine,
    models: StationModels,
    judge_run: run_hour.JudgeRun | None = None,
    task: Any = StationTask,
) -> run_hour.HourSummary:
    """Run the scene's clock as a replay; `judge_run` is the live judges' hook."""
    return await run_hour.run_hour(
        scene.CLOCK,
        stations=scene.STATIONS,
        sessions=session_factory,
        tools=run_hour.Tools(
            model=models,
            queries=run_sql.QueryRunner(engine, ("asof",)),
            search_for=lambda _clock: ListedSearch(pages("Nothing on")),
            judge_run=judge_run,
            task=task,
        ),
        run_set=REPLAY,
        now=lambda: NOW,
        wait=False,
    )


async def _rows[RowT](session_factory: Sessions, table: type[RowT]) -> list[RowT]:
    """Every row of `table`."""
    async with session_factory() as session:
        return list(await session.scalars(sqlalchemy.select(table)))


async def test_an_hour_saves_both_lists_and_every_station_s_decision(
    session_factory: Sessions, engine: sqlalchemy.ext.asyncio.AsyncEngine
) -> None:
    await scene.build(session_factory)
    models = StationModels()

    summary = await _hour(session_factory, engine, models)

    assert summary.status == tables.HourStatus.OK
    assert summary.listed == [scene.BOTH, scene.FILLS]
    assert sorted(summary.anomalies_sent) == [scene.SURGE, scene.BOTH]
    assert summary.runs == {scene.FILLS: "agent", scene.SURGE: "agent", scene.BOTH: "failed"}

    (hour,) = await _rows(session_factory, tables.AgentHour)
    assert (hour.clock, hour.run_kind, hour.label, hour.status) == (
        scene.CLOCK,
        tables.RunKind.REPLAY,
        "job-test",
        tables.HourStatus.OK,
    )
    assert hour.forecast_run_id is not None

    listed = sorted(await _rows(session_factory, tables.Need), key=lambda need: need.rank or 0)
    assert [(need.station_id, need.rank) for need in listed] == [(scene.BOTH, 1), (scene.FILLS, 2)]
    # What sets the order is saved, and no move: choosing one is the agent's job.
    assert all(need.turned_away for need in listed)
    assert {(need.direction, need.bikes_needed, need.by_when) for need in listed} == {
        (None, None, None)
    }

    fired = {row.station_id: row for row in await _rows(session_factory, tables.Anomaly)}
    assert {station: (row.kind, row.outcome, row.explained) for station, row in fired.items()} == {
        scene.SURGE: ("surge", "sent", "explained"),
        scene.BOTH: ("surge", "sent", "not_explained"),
    }

    decided = {row.station_id: row for row in await _rows(session_factory, tables.StationDecision)}
    assert set(decided) == {scene.FILLS, scene.SURGE, scene.BOTH}
    fills = decided[scene.FILLS]
    assert (fills.source, fills.direction, fills.bikes_needed, fills.by_when) == (
        "agent",
        "remove_bikes",
        1,
        "now",
    )
    assert (fills.on_need_list, fills.anomaly_fired) == (True, False)
    assert fills.reason == "It may fill [context]."
    both = decided[scene.BOTH]
    assert (both.source, both.reason, both.on_need_list, both.anomaly_fired) == (
        "failed",
        None,
        True,
        True,
    )
    assert (both.direction, both.bikes_needed, both.by_when) == (None, 0, None)
    assert (decided[scene.SURGE].on_need_list, decided[scene.SURGE].anomaly_fired) == (False, True)

    runs = {row.station_id: row for row in await _rows(session_factory, tables.AgentRun)}
    assert {station: row.status for station, row in runs.items()} == {
        scene.FILLS: "ok",
        scene.SURGE: "ok",
        scene.BOTH: "failed",
    }
    # Each run keeps its own configuration, with the tools exactly as the model got them.
    fills_settings = runs[scene.FILLS].settings
    assert fills_settings is not None
    assert {key: fills_settings[key] for key in ("model", "task", "max_turns")} == {
        "model": "scripted-model",
        "task": "station",
        "max_turns": 100,
    }
    assert fills_settings["web_search"] == {"results": 5, "chars_per_result": 1500}
    assert fills_settings["prompt_version"] == PROMPT_VERSION
    # Whole definitions, parameters included, exactly as the model was sent them.
    assert fills_settings["tools"] == models.tools[scene.NAMES[scene.FILLS]]
    assert [tool["function"]["name"] for tool in fills_settings["tools"]] == [
        "query_data",
        "web_search",
        "submit_decision",
    ]
    assert fills_settings["tools"][-1]["function"]["parameters"]["required"] == [
        "move",
        "reports",
    ]
    # The failed run's settings were made before its model call failed: the same tools it was sent.
    both_settings = runs[scene.BOTH].settings
    assert both_settings is not None
    assert both_settings["tools"] == models.tools[scene.NAMES[scene.BOTH]]
    assert both_settings == {**fills_settings, "tools": both_settings["tools"]}
    for station, saved in runs.items():
        assert (saved.task, saved.clock, saved.label) == ("station", scene.CLOCK, "job-test")
        assert decided[station].agent_run_id == saved.agent_run_id
    # The run set is never in what the agent reads.
    assert not any("replay" in brief.lower() or "job-test" in brief for brief in models.briefs)


async def test_a_rerun_of_the_same_clock_replaces_the_hour(
    session_factory: Sessions, engine: sqlalchemy.ext.asyncio.AsyncEngine
) -> None:
    await scene.build(session_factory)
    await _hour(session_factory, engine, StationModels())

    await _hour(session_factory, engine, StationModels())

    assert len(await _rows(session_factory, tables.AgentHour)) == 1
    assert len(await _rows(session_factory, tables.Need)) == 2
    assert len(await _rows(session_factory, tables.Anomaly)) == 2
    assert len(await _rows(session_factory, tables.StationDecision)) == 3


async def test_an_hour_with_no_forecast_made_at_the_clock_is_saved_as_missed(
    session_factory: Sessions, engine: sqlalchemy.ext.asyncio.AsyncEngine
) -> None:
    await scene.build(session_factory, forecast_at_clock=False)
    models = StationModels()

    summary = await _hour(session_factory, engine, models)

    assert summary.status == tables.HourStatus.MISSED
    (hour,) = await _rows(session_factory, tables.AgentHour)
    assert hour.status == tables.HourStatus.MISSED
    assert hour.why
    assert await _rows(session_factory, tables.Need) == []
    assert await _rows(session_factory, tables.StationDecision) == []
    assert models.briefs == []


async def test_the_judges_run_after_the_agents_own_answer_is_saved(
    session_factory: Sessions, engine: sqlalchemy.ext.asyncio.AsyncEngine
) -> None:
    await scene.build(session_factory)
    saved_when_called: dict[int, bool] = {}

    async def judge(record: Any, run_set: run_hour.RunSet, station: Any) -> None:
        assert (run_set, station.clock) == (REPLAY, scene.CLOCK)
        async with session_factory() as session:
            found = await session.scalar(
                sqlalchemy.select(tables.StationDecision.station_id).where(
                    tables.StationDecision.agent_run_id == record.agent_run_id
                )
            )
        assert found is not None
        assert found == station.station_id
        saved_when_called[found] = True
        if found == scene.FILLS:
            raise RuntimeError("a judge that breaks")

    summary = await _hour(session_factory, engine, StationModels(), judge)

    # BOTH ended with code's move, so it has no answer of the agent's to judge.
    assert saved_when_called == {scene.FILLS: True, scene.SURGE: True}
    # A broken judge touches neither the answer nor the other stations.
    assert summary.runs[scene.FILLS] == "agent"


async def test_the_judges_stop_with_the_hours_runs() -> None:
    """Live, a judge still busy at 35 past is stopped; the run is caught up later."""
    started = asyncio.get_running_loop().time()

    async def slow(*_: object) -> None:
        await asyncio.Event().wait()

    record = types.SimpleNamespace(agent_run_id=uuid.UUID(int=5))
    with structlog.testing.capture_logs() as logs:
        # Without the stop this test fails instead of hanging.
        async with asyncio.timeout(20):
            await run_hour._judge(
                slow,
                record,  # ty: ignore[invalid-argument-type] # only its id is read, for the log
                REPLAY,
                types.SimpleNamespace(clock=scene.CLOCK),  # ty: ignore[invalid-argument-type] # unread
                stop_at=NOW + datetime.timedelta(seconds=0.1),
                now=lambda: NOW,
            )

    assert asyncio.get_running_loop().time() - started < 5
    assert [log["event"] for log in logs] == ["station_judges_stopped"]


async def test_a_run_is_not_told_what_an_earlier_run_answered(
    session_factory: Sessions, engine: sqlalchemy.ext.asyncio.AsyncEngine
) -> None:
    await scene.build(session_factory)
    hour_id = uuid.uuid4()
    hour_before = {"hour_id": hour_id, "clock": scene.CLOCK - scene.HOUR}
    await save(
        session_factory,
        tables.AgentHour,
        [
            hour_before
            | {
                "run_kind": REPLAY.run_kind,
                "label": REPLAY.label,
                "status": tables.HourStatus.OK,
                "started_at": NOW,
            }
        ],
    )
    await save(
        session_factory,
        tables.StationDecision,
        [
            hour_before
            | {
                "station_id": scene.FILLS,
                "source": "agent",
                "on_need_list": True,
                "anomaly_fired": False,
                "direction": "remove_bikes",
                "bikes_needed": 5,
                "by_when": "now",
                "reason": "Bikes pile up by noon.",
                "reports": [],
                "saved_at": NOW,
            }
        ],
    )
    models = StationModels()

    await _hour(session_factory, engine, models)

    (fills_brief,) = [brief for brief in models.briefs if scene.NAMES[scene.FILLS] in brief]
    assert "pile up" not in fills_brief
    assert "earlier answers" not in fills_brief


async def test_each_run_is_told_where_its_station_is(
    session_factory: Sessions, engine: sqlalchemy.ext.asyncio.AsyncEngine
) -> None:
    await scene.build(session_factory)
    models = StationModels()

    await _hour(session_factory, engine, models)

    briefs = {
        station: next(brief for brief in models.briefs if scene.NAMES[station] in brief)
        for station in (scene.FILLS, scene.SURGE, scene.BOTH)
    }
    assert "- Arrondissement: 6th\n" in briefs[scene.FILLS]
    assert "- Latitude, longitude: 48.95100, 2.35000\n" in briefs[scene.FILLS]
    assert "- Arrondissement: 18th\n" in briefs[scene.SURGE]
    # A suburb's code names no arrondissement: none is given, and none guessed.
    assert "Arrondissement" not in briefs[scene.BOTH]
    assert "- Latitude, longitude: 48.95300, 2.35000\n" in briefs[scene.BOTH]


async def test_usual_riders_seen_in_four_hours_are_not_known_and_in_five_they_are(
    session_factory: Sessions, engine: sqlalchemy.ext.asyncio.AsyncEngine
) -> None:
    await scene.build(session_factory)
    # The scene holds one working day of these clock hours, 30 November. The 4 working days
    # from 24 November make 5 for 14:00-15:00 in Paris, and 3 of them make 4 for 15:00-16:00.
    seen = [(day, 14) for day in (24, 25, 26, 27)] + [(day, 15) for day in (24, 25, 26)]
    await save(
        session_factory,
        StationHour,
        [
            station_hour(scene.FILLS, utc(11, day, hour), pickups=2, returns=2, bikes=9, docks=11)
            for day, hour in seen
        ],
    )

    await _hour(session_factory, engine, StationModels())

    runs = {row.station_id: row for row in await _rows(session_factory, tables.AgentRun)}
    messages = runs[scene.FILLS].messages
    assert messages is not None
    lines = [line.strip("| ").split(" | ") for line in messages[1]["content"].splitlines()]
    usual = {cells[0]: cells[-2:] for cells in lines if len(cells) == 11}
    assert usual["14:00-15:00"] == ["2.0", "2.0"]
    assert usual["15:00-16:00"] == ["not known", "not known"]


async def test_each_saved_run_has_one_time_per_model_reply(
    session_factory: Sessions, engine: sqlalchemy.ext.asyncio.AsyncEngine
) -> None:
    await scene.build(session_factory)

    await _hour(session_factory, engine, StationModels())

    saved = {row.station_id: row for row in await _rows(session_factory, tables.AgentRun)}
    # FILLS answered on its first reply; BOTH's model gave no reply at all.
    assert saved[scene.FILLS].turns == 1
    (seconds,) = saved[scene.FILLS].reply_seconds or []
    assert seconds >= 0
    assert saved[scene.BOTH].reply_seconds == []
    for row in saved.values():
        assert len(row.reply_seconds or []) == row.turns
        assert "seconds" not in str(row.messages)


async def test_an_anomaly_answered_unexplained_is_saved_as_not_explained(
    session_factory: Sessions, engine: sqlalchemy.ext.asyncio.AsyncEngine
) -> None:
    await scene.build(session_factory)

    summary = await _hour(
        session_factory, engine, StationModels(fail=(), anomaly_kind="unexplained")
    )

    assert summary.runs[scene.SURGE] == "agent"
    fired = {row.station_id: row.explained for row in await _rows(session_factory, tables.Anomaly)}
    assert fired == {scene.SURGE: "not_explained", scene.BOTH: "not_explained"}


async def test_a_long_reason_is_saved_whole_for_the_move_and_the_report(
    session_factory: Sessions, engine: sqlalchemy.ext.asyncio.AsyncEngine
) -> None:
    # The agent is told how long a reason may be; code refuses no length.
    await scene.build(session_factory)
    move_reason = "The station fills [context] " + " ".join(f"m{n}" for n in range(300)) + "."
    report_reason = "Riders pile in [context] " + " ".join(f"r{n}" for n in range(300)) + "."

    summary = await _hour(
        session_factory,
        engine,
        StationModels(fail=(), move_reason=move_reason, report_reason=report_reason),
    )

    # SURGE has a report, where the move's reason was once refused above 32 words.
    assert summary.runs[scene.SURGE] == "agent"
    decided = {row.station_id: row for row in await _rows(session_factory, tables.StationDecision)}
    assert decided[scene.SURGE].reason == move_reason
    assert [report["reason"] for report in decided[scene.SURGE].reports] == [report_reason]
    assert decided[scene.FILLS].reason == move_reason


async def test_a_failure_before_the_runs_saves_the_hour_as_missed_and_raises(
    session_factory: Sessions,
    engine: sqlalchemy.ext.asyncio.AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await scene.build(session_factory)

    async def broken(*_args: Any) -> None:
        raise RuntimeError("the database went away")

    monkeypatch.setattr(run_hour, "_read_inputs", broken)

    with pytest.raises(RuntimeError):
        await _hour(session_factory, engine, StationModels())

    (hour,) = await _rows(session_factory, tables.AgentHour)
    assert (hour.status, hour.why) == (
        tables.HourStatus.MISSED,
        "The job failed before the station runs (RuntimeError).",
    )


async def test_a_station_whose_run_cannot_be_built_is_saved_as_failed_and_the_others_go_on(
    session_factory: Sessions,
    engine: sqlalchemy.ext.asyncio.AsyncEngine,
) -> None:
    await scene.build(session_factory)

    def breaks_for_surge(station: Any) -> Any:
        if station.station_id == scene.SURGE:
            raise RuntimeError("The brief could not be built.")
        return StationTask(station)

    summary = await _hour(session_factory, engine, StationModels(fail=()), task=breaks_for_surge)

    assert summary.status == tables.HourStatus.OK
    assert summary.runs == {scene.FILLS: "agent", scene.SURGE: "failed", scene.BOTH: "agent"}
    runs = {row.station_id: row for row in await _rows(session_factory, tables.AgentRun)}
    assert (runs[scene.SURGE].status, runs[scene.SURGE].error) == (
        "failed",
        "The run crashed (RuntimeError).",
    )
    assert runs[scene.SURGE].settings is None


async def test_the_settings_file_s_minimum_decides_who_gets_a_run(
    session_factory: Sessions,
    engine: sqlalchemy.ext.asyncio.AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await scene.build(session_factory)
    chosen = settings.job_settings()
    out_of_reach = chosen.need_list.model_copy(update={"min_turned_away": 1000.0})
    monkeypatch.setattr(
        run_hour.settings,
        "job_settings",
        lambda: chosen.model_copy(update={"need_list": out_of_reach}),
    )

    summary = await _hour(session_factory, engine, StationModels(fail=()))

    assert summary.listed == []
    # A station with an anomaly still gets its run.
    assert set(summary.runs) == {scene.SURGE, scene.BOTH}


async def test_an_hour_with_no_listed_station_and_no_anomaly_runs_nothing_and_is_ok(
    session_factory: Sessions,
    engine: sqlalchemy.ext.asyncio.AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await scene.build(session_factory)
    monkeypatch.setattr(
        run_hour.riders_turned_away, "need_list", lambda worked, *, min_turned_away: []
    )
    monkeypatch.setattr(run_hour.abnormal_trips, "outcome", lambda now, *, before: None)
    models = StationModels()

    summary = await _hour(session_factory, engine, models)

    assert summary.status == tables.HourStatus.OK
    assert (summary.listed, summary.anomalies_sent, summary.runs) == ([], [], {})
    assert models.briefs == []
    (hour,) = await _rows(session_factory, tables.AgentHour)
    assert hour.status == tables.HourStatus.OK
    assert [row.status for row in await _rows(session_factory, tables.Need)] == []
    assert await _rows(session_factory, tables.StationDecision) == []
    assert await _rows(session_factory, tables.AgentRun) == []


async def test_a_listed_station_s_steps_keep_the_averages_the_agent_is_shown(
    session_factory: Sessions,
    engine: sqlalchemy.ext.asyncio.AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await scene.build(session_factory)
    worked: dict[int, riders_turned_away.Need] = {}
    real_work_out = riders_turned_away.work_out

    def records(
        station: riders_turned_away.StationNow, **settings_given: Any
    ) -> riders_turned_away.Need:
        worked[station.station_id] = real_work_out(station, **settings_given)
        return worked[station.station_id]

    monkeypatch.setattr(run_hour.riders_turned_away, "work_out", records)

    await _hour(session_factory, engine, StationModels())

    saved = {row.station_id: row for row in await _rows(session_factory, tables.Need)}
    for station in (scene.FILLS, scene.BOTH):
        steps = saved[station].steps
        assert steps is not None
        assert [step["pickups_average"] for step in steps] == worked[station].pickups_average
        assert [step["returns_average"] for step in steps] == worked[station].returns_average
