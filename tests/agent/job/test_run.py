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
from tests.agent.job.models import SAVED_NOTE, StationModels
from tests.agent.review.fakes import ListedSearch, pages
from velib.agent import tables
from velib.agent.job import run
from velib.agent.job.choosing import needs
from velib.agent.job.setup import settings
from velib.agent.review.station.prompt import PROMPT_VERSION
from velib.agent.review.station.task import StationTask
from velib.agent.review.tools import sql

type Sessions = sqlalchemy.ext.asyncio.async_sessionmaker[sqlalchemy.ext.asyncio.AsyncSession]

REPLAY = run.RunSet(tables.RunKind.REPLAY, "job-test")
NOW = scene.CLOCK + datetime.timedelta(minutes=10)


async def _hour(
    session_factory: Sessions,
    engine: sqlalchemy.ext.asyncio.AsyncEngine,
    models: StationModels,
    judge_run: run.JudgeRun | None = None,
    task: Any = StationTask,
) -> run.HourSummary:
    """Run the scene's clock as a replay; `judge_run` is the live judges' hook."""
    return await run.run_hour(
        scene.CLOCK,
        stations=scene.STATIONS,
        sessions=session_factory,
        tools=run.Tools(
            model=models,
            queries=sql.QueryRunner(engine, ("asof",)),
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
    assert summary.listed == [scene.FILLS, scene.BOTH]
    assert sorted(summary.anomalies_sent) == [scene.SURGE, scene.BOTH]
    assert summary.runs == {scene.FILLS: "agent", scene.SURGE: "agent", scene.BOTH: "fallback"}

    (hour,) = await _rows(session_factory, tables.AgentHour)
    assert (hour.clock, hour.run_kind, hour.label, hour.status) == (
        scene.CLOCK,
        tables.RunKind.REPLAY,
        "job-test",
        tables.HourStatus.OK,
    )
    assert hour.forecast_run_id is not None

    listed = sorted(await _rows(session_factory, tables.Need), key=lambda need: need.rank or 0)
    assert [(need.station_id, need.rank) for need in listed] == [(scene.FILLS, 1), (scene.BOTH, 2)]
    assert (listed[0].direction, listed[0].bikes_needed) == ("remove_bikes", 6)

    fired = {row.station_id: row for row in await _rows(session_factory, tables.Anomaly)}
    assert {station: (row.kind, row.outcome, row.explained) for station, row in fired.items()} == {
        scene.SURGE: ("surge", "sent", "explained"),
        scene.BOTH: ("surge", "sent", "not_explained"),
    }

    decided = {row.station_id: row for row in await _rows(session_factory, tables.StationDecision)}
    assert set(decided) == {scene.FILLS, scene.SURGE, scene.BOTH}
    fills = decided[scene.FILLS]
    assert (fills.source, fills.decision, fills.direction, fills.bikes_needed) == (
        "agent",
        "keep",
        "remove_bikes",
        6,
    )
    assert (fills.on_need_list, fills.anomaly_fired) == (True, False)
    assert fills.reason == "As code proposes [context]."
    assert fills.note_for_next_run == SAVED_NOTE
    both = decided[scene.BOTH]
    assert both.note_for_next_run is None
    assert (both.source, both.decision, both.on_need_list, both.anomaly_fired) == (
        "fallback",
        None,
        True,
        True,
    )
    assert (both.direction, both.bikes_needed) == (listed[1].direction, listed[1].bikes_needed)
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
        "note_for_next_run",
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

    async def judge(record: Any, run_set: run.RunSet, station: Any) -> None:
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
            await run._judge(
                slow,
                record,  # ty: ignore[invalid-argument-type] # only its id is read, for the log
                REPLAY,
                types.SimpleNamespace(clock=scene.CLOCK),  # ty: ignore[invalid-argument-type] # unread
                stop_at=NOW + datetime.timedelta(seconds=0.1),
                now=lambda: NOW,
            )

    assert asyncio.get_running_loop().time() - started < 5
    assert [log["event"] for log in logs] == ["station_judges_stopped"]


async def _earlier_hour(
    session_factory: Sessions,
    label: str,
    source: str,
    reason: str,
    back: int = 1,
    note: str | None = None,
    reports: list[dict[str, Any]] | None = None,
) -> None:
    """A saved hour `back` hours before the clock, with one decision for FILLS."""
    hour_id = uuid.uuid4()
    async with session_factory.begin() as session:
        session.add(
            tables.AgentHour(
                hour_id=hour_id,
                clock=scene.CLOCK - back * scene.HOUR,
                run_kind=tables.RunKind.REPLAY,
                label=label,
                status=tables.HourStatus.OK,
                started_at=NOW,
            )
        )
        await session.flush()
        session.add(
            tables.StationDecision(
                hour_id=hour_id,
                clock=scene.CLOCK - back * scene.HOUR,
                station_id=scene.FILLS,
                source=source,
                on_need_list=True,
                anomaly_fired=False,
                decision="keep" if source == "agent" else None,
                direction="remove_bikes",
                bikes_needed=5,
                by_when="now",
                reason=reason,
                reports=reports or [],
                note_for_next_run=note,
                saved_at=NOW,
            )
        )


async def test_a_run_is_told_only_its_own_set_s_earlier_answers_without_citations(
    session_factory: Sessions, engine: sqlalchemy.ext.asyncio.AsyncEngine
) -> None:
    await scene.build(session_factory)
    await _earlier_hour(
        session_factory,
        "job-test",
        "agent",
        "Bikes pile up [q1] by noon.",
        note="No transport strike today [w2]; market until 13:30.",
    )
    await _earlier_hour(session_factory, "other-set", "agent", "From another set entirely.")
    await _earlier_hour(session_factory, "job-test", "fallback", "Code's own move.", back=2)
    await _earlier_hour(
        session_factory, "job-test", "agent", "Six hours back.", back=6, note="A stale note."
    )
    await _earlier_hour(session_factory, "job-test", "agent", "Seven hours back.", back=7)
    models = StationModels()

    await _hour(session_factory, engine, models)

    (fills_brief,) = [brief for brief in models.briefs if scene.NAMES[scene.FILLS] in brief]
    assert "Bikes pile up by noon." in fills_brief
    assert "[q1]" not in fills_brief
    # The note it left comes with it, brackets stripped too.
    assert "No transport strike today; market until 13:30." in fills_brief
    # Only the newest answer's note is shown.
    assert "A stale note." not in fills_brief
    assert "another set" not in fills_brief
    # Only the agent's own answers, from the last 6 hours.
    assert "Six hours back." in fills_brief
    assert "Code's own move." not in fills_brief
    assert "Seven hours back." not in fills_brief


async def test_an_answer_saved_with_a_kind_and_key_since_dropped_is_still_read(
    session_factory: Sessions, engine: sqlalchemy.ext.asyncio.AsyncEngine
) -> None:
    # An answer saved under older instructions keeps its kind and its count in the JSON.
    await scene.build(session_factory)
    old = {"kind": "faulty_bikes", "faulty_bikes_count": 2, "reason": "Two never left [q1]."}
    await _earlier_hour(session_factory, "job-test", "agent", "Older [q1].", reports=[old])
    models = StationModels()

    summary = await _hour(session_factory, engine, models)

    assert summary.runs[scene.FILLS] == "agent"
    (fills_brief,) = [brief for brief in models.briefs if scene.NAMES[scene.FILLS] in brief]
    assert "- Report: faulty_bikes: Two never left.\n" in fills_brief + "\n"
    assert "2 bikes" not in fills_brief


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
    # The agent is told how long a reason may be; code refuses no length (owner, 16 Dec).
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

    monkeypatch.setattr(run, "_read_inputs", broken)

    with pytest.raises(RuntimeError):
        await _hour(session_factory, engine, StationModels())

    (hour,) = await _rows(session_factory, tables.AgentHour)
    assert (hour.status, hour.why) == (
        tables.HourStatus.MISSED,
        "The job failed before the station runs (RuntimeError).",
    )


async def test_a_station_whose_run_cannot_be_built_gets_the_fallback_and_the_others_go_on(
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
    assert summary.runs == {scene.FILLS: "agent", scene.SURGE: "fallback", scene.BOTH: "agent"}
    runs = {row.station_id: row for row in await _rows(session_factory, tables.AgentRun)}
    assert (runs[scene.SURGE].status, runs[scene.SURGE].error) == (
        "failed",
        "The run crashed (RuntimeError).",
    )
    assert runs[scene.SURGE].settings is None


def test_a_listed_need_with_no_bikes_to_move_saves_no_deadline() -> None:
    chosen = settings.job_settings().need_list
    none_help = needs.Need(
        station_id=scene.FILLS,
        bikes_now=20,
        docks=20,
        direction="remove_bikes",
        first_step=1,
        by_when_step=2,
        bikes_needed=0,
        chance=0.4,
        riders_expected=6.0,
    )
    row = run._need_row(uuid.uuid4(), scene.CLOCK, none_help, 1, "x", {}, [], chosen)
    assert (row.bikes_needed, row.by_when, row.deadline_ts) == (0, None, None)
    some = none_help.model_copy(update={"bikes_needed": 4})
    row = run._need_row(uuid.uuid4(), scene.CLOCK, some, 1, "x", {}, [], chosen)
    assert row.by_when is not None
    assert row.deadline_ts == scene.CLOCK + scene.HOUR


async def test_the_need_list_is_made_in_the_order_the_settings_file_names(
    session_factory: Sessions,
    engine: sqlalchemy.ext.asyncio.AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await scene.build(session_factory)
    asked: list[str] = []
    real = needs.need_list

    def records(worked: Any, *, order: needs.Order) -> list[needs.Need]:
        asked.append(order)
        return real(worked, order=order)

    monkeypatch.setattr(run.needs, "need_list", records)
    chosen = settings.job_settings()
    old_order = chosen.model_copy(
        update={"need_list": chosen.need_list.model_copy(update={"order": "chance"})}
    )

    await _hour(session_factory, engine, StationModels())
    monkeypatch.setattr(run.settings, "job_settings", lambda: old_order)
    await _hour(session_factory, engine, StationModels())

    assert asked == ["chance_times_riders", "chance"]


async def test_an_hour_with_no_listed_station_and_no_anomaly_runs_nothing_and_is_ok(
    session_factory: Sessions,
    engine: sqlalchemy.ext.asyncio.AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await scene.build(session_factory)
    monkeypatch.setattr(run.needs, "need_list", lambda worked, *, order: [])
    monkeypatch.setattr(run.anomaly, "outcome", lambda now, *, before: None)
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


async def test_a_listed_station_s_steps_keep_the_averages_its_move_was_sized_on(
    session_factory: Sessions,
    engine: sqlalchemy.ext.asyncio.AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await scene.build(session_factory)
    worked: dict[int, needs.Need] = {}
    real_work_out = needs.work_out

    def records(station: needs.StationNow, **settings_given: Any) -> needs.Need:
        worked[station.station_id] = real_work_out(station, **settings_given)
        return worked[station.station_id]

    monkeypatch.setattr(run.needs, "work_out", records)

    await _hour(session_factory, engine, StationModels())

    saved = {row.station_id: row for row in await _rows(session_factory, tables.Need)}
    for station in (scene.FILLS, scene.BOTH):
        steps = saved[station].steps
        assert steps is not None
        assert [step["pickups_average"] for step in steps] == worked[station].pickups_average
        assert [step["returns_average"] for step in steps] == worked[station].returns_average
