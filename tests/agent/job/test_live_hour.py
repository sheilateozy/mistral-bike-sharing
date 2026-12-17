"""The live job's own rules, on a real database: the forecast wait, the stop at 35 past, lost hours.

The wall clock is faked: the forecast wait's pause moves it forward instead of sleeping.
"""

import asyncio
import datetime
import uuid
from collections.abc import Awaitable, Callable

import pytest
import sqlalchemy
import sqlalchemy.ext.asyncio
import structlog
import structlog.testing

from tests.agent.job import scene
from tests.agent.job.scripted_models import StationModels
from tests.agent.station_agent.fakes import ListedSearch, pages
from velib.agent import tables
from velib.agent.job import run_hour
from velib.agent.station_agent.prompts.system_message import PROMPT_VERSION
from velib.agent.station_agent.tools import run_sql

type Sessions = sqlalchemy.ext.asyncio.async_sessionmaker[sqlalchemy.ext.asyncio.AsyncSession]

LIVE = run_hour.RunSet(tables.RunKind.LIVE, None)
MINUTE = datetime.timedelta(minutes=1)


class WallClock:
    """A wall clock that only moves when the job pauses; `at_pause` runs after each pause."""

    def __init__(self, start: datetime.datetime) -> None:
        self.now = start
        self.pauses: list[float] = []
        self.at_pause: Callable[[datetime.datetime], Awaitable[None]] | None = None

    def __call__(self) -> datetime.datetime:
        """The time now."""
        return self.now

    async def sleep(self, seconds: float) -> None:
        """Move the clock on by `seconds`, at once."""
        self.pauses.append(seconds)
        self.now += datetime.timedelta(seconds=seconds)
        if self.at_pause is not None:
            await self.at_pause(self.now)


async def _live_hour(
    session_factory: Sessions,
    engine: sqlalchemy.ext.asyncio.AsyncEngine,
    clock: WallClock,
    models: StationModels,
    judge_run: run_hour.JudgeRun | None = None,
) -> run_hour.HourSummary:
    """Run the scene's clock as the live job does: waiting, with the stop at 35 past."""
    return await run_hour.run_hour(
        scene.CLOCK,
        stations=scene.STATIONS,
        sessions=session_factory,
        tools=run_hour.Tools(
            model=models,
            queries=run_sql.QueryRunner(engine, ("asof",)),
            search_for=lambda _clock: ListedSearch(pages("Nothing on")),
            judge_run=judge_run,
        ),
        run_set=LIVE,
        now=clock,
        wait=True,
    )


async def _hours(session_factory: Sessions) -> dict[datetime.datetime, tables.AgentHour]:
    """Every saved hour, by clock."""
    async with session_factory() as session:
        return {
            row.clock: row for row in await session.scalars(sqlalchemy.select(tables.AgentHour))
        }


async def test_a_forecast_that_never_comes_is_looked_for_every_15_s_until_25_past(
    session_factory: Sessions,
    engine: sqlalchemy.ext.asyncio.AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await scene.build(session_factory, forecast_at_clock=False, live=True)
    clock = WallClock(scene.CLOCK + 8 * MINUTE)
    monkeypatch.setattr(run_hour, "_sleep", clock.sleep)
    models = StationModels()

    summary = await _live_hour(session_factory, engine, clock, models)

    assert summary.status == tables.HourStatus.MISSED
    assert clock.now == scene.CLOCK + 25 * MINUTE
    assert set(clock.pauses) == {15.0}
    assert len(clock.pauses) == 17 * 4
    (hour,) = (await _hours(session_factory)).values()
    assert (hour.status, hour.why) == ("missed", "No forecast made at this hour arrived in time.")
    assert models.briefs == []


async def test_a_forecast_that_comes_at_20_past_is_used(
    session_factory: Sessions,
    engine: sqlalchemy.ext.asyncio.AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await scene.build(session_factory, forecast_at_clock=False, live=True)
    clock = WallClock(scene.CLOCK + 8 * MINUTE)

    async def forecast_lands(now: datetime.datetime) -> None:
        if now == scene.CLOCK + 20 * MINUTE:
            await scene.save_forecast(session_factory, scene.CLOCK, live=True)

    clock.at_pause = forecast_lands
    monkeypatch.setattr(run_hour, "_sleep", clock.sleep)

    summary = await _live_hour(session_factory, engine, clock, StationModels())

    assert summary.status == tables.HourStatus.OK
    assert clock.now == scene.CLOCK + 20 * MINUTE
    assert summary.runs == {scene.FILLS: "agent", scene.SURGE: "agent", scene.BOTH: "failed"}


async def test_a_run_still_going_at_35_past_is_stopped_and_is_saved_as_failed(
    session_factory: Sessions, engine: sqlalchemy.ext.asyncio.AsyncEngine
) -> None:
    await scene.build(session_factory, live=True)
    # A fraction of a second before the stop: the quick runs end, FILLS's never does.
    clock = WallClock(scene.CLOCK + 35 * MINUTE - datetime.timedelta(seconds=0.5))

    # Without the stop the hour would never end: the test fails instead of hanging.
    async with asyncio.timeout(10):
        models = StationModels(fail=(), hang=(scene.FILLS,))
        summary = await _live_hour(session_factory, engine, clock, models)

    assert summary.runs == {scene.FILLS: "failed", scene.SURGE: "agent", scene.BOTH: "agent"}
    async with session_factory() as session:
        stopped = await session.scalar(
            sqlalchemy.select(tables.AgentRun).where(tables.AgentRun.station_id == scene.FILLS)
        )
    assert stopped is not None
    assert (stopped.status, stopped.error) == ("failed", "Stopped with the job at 35 past.")
    # Its configuration is saved even though it never finished.
    assert stopped.settings is not None
    assert stopped.settings["max_turns"] == 100
    assert stopped.settings["prompt_version"] == PROMPT_VERSION
    assert stopped.settings["tools"] == models.tools[scene.NAMES[scene.FILLS]]


async def test_a_pod_stopped_while_the_judges_run_leaves_a_finished_hour_that_never_runs_again(
    session_factory: Sessions, engine: sqlalchemy.ext.asyncio.AsyncEngine
) -> None:
    await scene.build(session_factory, live=True)
    clock = WallClock(scene.CLOCK + 10 * MINUTE)

    judging = asyncio.Event()

    async def slow_judge(*_: object) -> None:
        judging.set()
        await asyncio.Event().wait()

    async with asyncio.timeout(30):
        pod = asyncio.create_task(
            _live_hour(session_factory, engine, clock, StationModels(), slow_judge)
        )
        await judging.wait()
        pod.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pod
    (hour,) = (await _hours(session_factory)).values()
    assert hour.status == tables.HourStatus.OK

    # The pod that replaces it spends nothing and keeps the answers.
    models = StationModels()
    summary = await _live_hour(session_factory, engine, clock, models)
    assert (summary.status, models.briefs) == (tables.HourStatus.OK, [])
    (after,) = (await _hours(session_factory)).values()
    assert after.hour_id == hour.hour_id


async def _live_hour_row(
    session_factory: Sessions, clock: datetime.datetime, status: tables.HourStatus
) -> None:
    """Save a live hour at `clock` with `status`, as an earlier job left it."""
    async with session_factory.begin() as session:
        session.add(
            tables.AgentHour(
                hour_id=uuid.uuid4(),
                clock=clock,
                run_kind=tables.RunKind.LIVE,
                label=None,
                status=status,
                started_at=clock + 8 * MINUTE,
            )
        )


@pytest.mark.parametrize("left", [tables.HourStatus.MISSED, tables.HourStatus.RUNNING])
async def test_a_live_hour_that_did_not_finish_runs_again(
    session_factory: Sessions,
    engine: sqlalchemy.ext.asyncio.AsyncEngine,
    left: tables.HourStatus,
) -> None:
    """The retry of a job that failed (missed) or was killed (still running) does the hour."""
    await scene.build(session_factory, live=True)
    await _live_hour_row(session_factory, scene.CLOCK, left)
    models = StationModels()

    await _live_hour(session_factory, engine, WallClock(scene.CLOCK + 10 * MINUTE), models)

    assert models.briefs != []
    assert (await _hours(session_factory))[scene.CLOCK].status == tables.HourStatus.OK


async def test_a_live_hour_records_the_earlier_hours_that_never_finished_as_missed(
    session_factory: Sessions, engine: sqlalchemy.ext.asyncio.AsyncEngine
) -> None:
    await scene.build(session_factory, live=True)
    # 4 hours back finished; 3 back was stopped mid-run; 2 and 1 back never started.
    await _live_hour_row(session_factory, scene.CLOCK - 4 * scene.HOUR, tables.HourStatus.OK)
    await _live_hour_row(session_factory, scene.CLOCK - 3 * scene.HOUR, tables.HourStatus.RUNNING)
    clock = WallClock(scene.CLOCK + 8 * MINUTE)

    await _live_hour(session_factory, engine, clock, StationModels())

    hours = await _hours(session_factory)
    assert {at: (row.status, row.why) for at, row in hours.items()} == {
        scene.CLOCK - 4 * scene.HOUR: ("ok", None),
        scene.CLOCK - 3 * scene.HOUR: ("missed", "The job stopped before it finished."),
        scene.CLOCK - 2 * scene.HOUR: ("missed", "The job never ran for this hour."),
        scene.CLOCK - scene.HOUR: ("missed", "The job never ran for this hour."),
        scene.CLOCK: ("ok", None),
    }


async def test_hours_never_run_are_recorded_at_most_2_days_back(
    session_factory: Sessions, engine: sqlalchemy.ext.asyncio.AsyncEngine
) -> None:
    await scene.build(session_factory, live=True)
    # The job was off for 5 days: only the last 2 days of lost hours are written.
    await _live_hour_row(session_factory, scene.CLOCK - 5 * 24 * scene.HOUR, tables.HourStatus.OK)

    with structlog.testing.capture_logs() as logs:
        await _live_hour(
            session_factory, engine, WallClock(scene.CLOCK + 8 * MINUTE), StationModels()
        )

    missed = sorted(
        at for at, row in (await _hours(session_factory)).items() if row.status == "missed"
    )
    assert len(missed) == 48
    assert (missed[0], missed[-1]) == (scene.CLOCK - 48 * scene.HOUR, scene.CLOCK - scene.HOUR)
    # One warning an alert can match, with the hours it recorded.
    (said,) = [log for log in logs if log["event"] == "agent_hours_never_ran"]
    assert said["log_level"] == "warning"
    assert said["count"] == 48
    assert (said["first"], said["last"]) == (missed[0].isoformat(), missed[-1].isoformat())


async def test_the_first_live_hour_records_no_earlier_hours(
    session_factory: Sessions, engine: sqlalchemy.ext.asyncio.AsyncEngine
) -> None:
    await scene.build(session_factory, live=True)

    with structlog.testing.capture_logs() as logs:
        await _live_hour(
            session_factory, engine, WallClock(scene.CLOCK + 8 * MINUTE), StationModels()
        )

    assert list(await _hours(session_factory)) == [scene.CLOCK]
    assert not [log for log in logs if log["event"] == "agent_hours_never_ran"]


async def test_an_anomaly_at_a_station_with_no_forecast_is_saved_as_failed(
    session_factory: Sessions, engine: sqlalchemy.ext.asyncio.AsyncEngine
) -> None:
    await scene.build(session_factory, live=True)
    # SURGE fired, but the forecast made at the clock left it out: no run can be built.
    async with session_factory.begin() as session:
        await session.execute(
            sqlalchemy.delete(tables.Forecast).where(
                tables.Forecast.station_id == scene.SURGE, tables.Forecast.as_of == scene.CLOCK
            )
        )
    models = StationModels()

    summary = await _live_hour(session_factory, engine, WallClock(scene.CLOCK + 8 * MINUTE), models)

    assert scene.SURGE in summary.anomalies_sent
    assert scene.SURGE not in summary.runs
    assert not any(scene.NAMES[scene.SURGE] in brief for brief in models.briefs)
    async with session_factory() as session:
        need = await session.scalar(
            sqlalchemy.select(tables.Need).where(tables.Need.station_id == scene.SURGE)
        )
        decided = await session.scalar(
            sqlalchemy.select(tables.StationDecision).where(
                tables.StationDecision.station_id == scene.SURGE
            )
        )
        fired = await session.scalar(
            sqlalchemy.select(tables.Anomaly).where(tables.Anomaly.station_id == scene.SURGE)
        )
    assert need is not None
    assert need.status == "no_forecast"
    assert decided is not None
    assert (decided.source, decided.agent_run_id, decided.bikes_needed, decided.direction) == (
        "failed",
        None,
        0,
        None,
    )
    assert (decided.on_need_list, decided.anomaly_fired) == (False, True)
    assert fired is not None
    assert fired.explained == "not_explained"
