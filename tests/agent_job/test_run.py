"""One whole hour of the job on a real database, with a scripted model per station.

The scene (see `scene.py`) puts FILLS on the need list only, SURGE on the anomaly
list only, BOTH on both and CALM on neither. Each station's model is scripted by
the station's name in its brief, because the runs go at the same time.
"""

import datetime
import uuid
from collections.abc import Sequence
from typing import Any

import pytest
import sqlalchemy
import sqlalchemy.ext.asyncio

from tests.agent_job import scene
from tests.review.fakes import ListedSearch, call, pages, says
from velib.agent import tables
from velib.agent.job import run
from velib.agent.review import model, sql

type Sessions = sqlalchemy.ext.asyncio.async_sessionmaker[sqlalchemy.ext.asyncio.AsyncSession]

REPLAY = run.RunSet(tables.RunKind.REPLAY, "job-test")
NOW = scene.CLOCK + datetime.timedelta(minutes=10)
KEEP = {"decision": "keep", "direction": None, "bikes_needed": None, "by_when": None}


class StationModels:
    """Keeps every station's move as code proposed it; BOTH's model call fails."""

    name = "scripted-model"

    def __init__(self) -> None:
        self.briefs: list[str] = []

    async def complete(
        self, messages: Sequence[dict[str, Any]], tools: Sequence[dict[str, Any]], cache_key: str
    ) -> model.ModelReply:
        """Fail for BOTH; for anyone else, submit a keep that cites the context."""
        del tools, cache_key
        brief = str(messages[1]["content"])
        self.briefs.append(brief)
        if scene.NAMES[scene.BOTH] in brief:
            raise model.ModelCallFailed("The model gave no reply.")
        reports = []
        if "an anomaly fired here" in brief:
            reports = [
                {"kind": "ordinary", "faulty_bikes_count": None, "reason": "A burst [context]."}
            ]
        answer = {"move": KEEP | {"reason": "As code proposes [context]."}, "reports": reports}
        return says(call("submit_decision", "c1", **answer))


async def _hour(
    session_factory: Sessions, engine: sqlalchemy.ext.asyncio.AsyncEngine, models: StationModels
) -> run.HourSummary:
    """Run the scene's clock as a replay."""
    return await run.run_hour(
        scene.CLOCK,
        stations=scene.STATIONS,
        sessions=session_factory,
        tools=run.Tools(
            model=models,
            queries=sql.QueryRunner(engine, ("asof",)),
            search_for=lambda _clock: ListedSearch(pages("Nothing on")),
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
    both = decided[scene.BOTH]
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
    assert (runs[scene.FILLS].decision, runs[scene.FILLS].move) == ("keep", None)
    assert runs[scene.FILLS].reason == "As code proposes [context]."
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


async def test_live_evals_run_after_the_answer_is_saved(
    session_factory: Sessions,
    engine: sqlalchemy.ext.asyncio.AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await scene.build(session_factory)
    saved_when_called: dict[int, bool] = {}

    async def evals(record: Any, station: Any) -> None:
        async with session_factory() as session:
            found = await session.scalar(
                sqlalchemy.select(tables.StationDecision.station_id).where(
                    tables.StationDecision.agent_run_id == record.agent_run_id
                )
            )
        saved_when_called[station.station_id] = found is not None
        if station.station_id == scene.FILLS:
            raise RuntimeError("an eval that breaks")

    monkeypatch.setattr(run, "live_evals", evals)

    summary = await _hour(session_factory, engine, StationModels())

    assert saved_when_called == {scene.FILLS: True, scene.SURGE: True, scene.BOTH: True}
    # A broken eval touches neither the answer nor the other stations.
    assert summary.runs[scene.FILLS] == "agent"


async def _earlier_hour(session_factory: Sessions, label: str, source: str, reason: str) -> None:
    """A saved hour an hour before the clock, with one decision for FILLS."""
    hour_id = uuid.uuid4()
    async with session_factory.begin() as session:
        session.add(
            tables.AgentHour(
                hour_id=hour_id,
                clock=scene.CLOCK - scene.HOUR,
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
                clock=scene.CLOCK - scene.HOUR,
                station_id=scene.FILLS,
                source=source,
                on_need_list=True,
                anomaly_fired=False,
                decision="keep" if source == "agent" else None,
                direction="remove_bikes",
                bikes_needed=5,
                by_when="now",
                reason=reason,
                reports=[],
                saved_at=NOW,
            )
        )


async def test_a_run_is_told_only_its_own_set_s_earlier_answers_without_citations(
    session_factory: Sessions, engine: sqlalchemy.ext.asyncio.AsyncEngine
) -> None:
    await scene.build(session_factory)
    await _earlier_hour(session_factory, "job-test", "agent", "Bikes pile up [q1] by noon.")
    await _earlier_hour(session_factory, "other-set", "agent", "From another set entirely.")
    models = StationModels()

    await _hour(session_factory, engine, models)

    (fills_brief,) = [brief for brief in models.briefs if scene.NAMES[scene.FILLS] in brief]
    assert "Bikes pile up by noon." in fills_brief
    assert "[q1]" not in fills_brief
    assert "another set" not in fills_brief


class Unexplained(StationModels):
    """Answers every anomaly with `unexplained`, and BOTH's call no longer fails."""

    async def complete(
        self, messages: Sequence[dict[str, Any]], tools: Sequence[dict[str, Any]], cache_key: str
    ) -> model.ModelReply:
        """Keep the move; report the anomaly as unexplained."""
        del tools, cache_key
        brief = str(messages[1]["content"])
        self.briefs.append(brief)
        reports = []
        if "an anomaly fired here" in brief:
            reports = [
                {"kind": "unexplained", "faulty_bikes_count": None, "reason": "No cause [context]."}
            ]
        answer = {"move": KEEP | {"reason": "As code proposes [context]."}, "reports": reports}
        return says(call("submit_decision", "c1", **answer))


async def test_an_anomaly_answered_unexplained_is_saved_as_not_explained(
    session_factory: Sessions, engine: sqlalchemy.ext.asyncio.AsyncEngine
) -> None:
    await scene.build(session_factory)

    summary = await _hour(session_factory, engine, Unexplained())

    assert summary.runs[scene.SURGE] == "agent"
    fired = {row.station_id: row.explained for row in await _rows(session_factory, tables.Anomaly)}
    assert fired == {scene.SURGE: "not_explained", scene.BOTH: "not_explained"}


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
