"""Past days run together: each on its own label, then judged and scored, on one set of tools."""

import asyncio
import datetime
import uuid
from typing import Any

import pytest
import sqlalchemy
import sqlalchemy.ext.asyncio
import structlog.testing

from tests.agent.job import scene
from tests.agent.job.scripted_models import StationModels
from tests.agent.job.test_command import MARKER, _said_anywhere, wiring
from tests.agent.station_agent.fakes import ListedSearch, pages
from tests.support.agent_rows import save
from velib.agent import tables
from velib.agent.job import run_hour as job_run
from velib.agent.job.__main__ import Opened
from velib.agent.job.run_hour import Tools
from velib.agent.station_agent.tools import run_sql
from velib.evals import days

type Sessions = sqlalchemy.ext.asyncio.async_sessionmaker[sqlalchemy.ext.asyncio.AsyncSession]

HOUR = datetime.timedelta(hours=1)
__all__ = ["wiring"]  # a fixture, found by its name
# The scene's clock, 1 December at 14:00 in Paris, is the only one with a forecast.
DAYS = [datetime.date(2026, 12, 1), datetime.date(2026, 12, 2)]
LABELS = ["try-2026-12-01", "try-2026-12-02"]


def opened(sessions: Sessions, engine: Any, models: StationModels) -> Opened:
    """The job's tools, with a scripted model and search."""
    return Opened(
        stations=scene.STATIONS,
        sessions=sessions,
        tools=Tools(
            model=models,
            queries=run_sql.QueryRunner(engine, ("asof",)),
            search_for=lambda _clock: ListedSearch(pages("Nothing on")),
        ),
    )


async def _hours(sessions: Sessions) -> dict[tuple[str | None, datetime.datetime], uuid.UUID]:
    async with sessions() as session:
        rows = await session.scalars(sqlalchemy.select(tables.AgentHour))
        return {(row.label, row.clock): row.hour_id for row in rows}


@pytest.fixture
def steps(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    """What was judged and scored, in order; neither calls anything."""
    done: list[tuple[str, str]] = []

    async def judge(_sessions: Any, _make: Any, *, run_kind: str, label: str) -> int:
        assert run_kind == tables.RunKind.REPLAY
        done.append(("judged", label))
        return 0

    async def write(_sessions: Any, run_set: Any, stations: Any) -> list[Any]:
        assert tuple(stations) == scene.STATIONS
        done.append(("scored", run_set.label))
        return []

    monkeypatch.setattr(days.judges, "judge_set", judge)
    monkeypatch.setattr(days.score_writer, "write_scores", write)
    return done


async def test_each_day_runs_its_24_hours_on_its_own_label_then_is_judged_and_scored(
    session_factory: Sessions,
    engine: sqlalchemy.ext.asyncio.AsyncEngine,
    steps: list[tuple[str, str]],
) -> None:
    await scene.build(session_factory)
    models = StationModels(fail=())

    assert await days.run_days(DAYS, "try", opened(session_factory, engine, models)) == []

    hours = await _hours(session_factory)
    first = datetime.datetime(2026, 11, 30, 23, tzinfo=datetime.UTC)
    assert set(hours) == {
        (label, first + (24 * day + hour) * HOUR)
        for day, label in enumerate(LABELS)
        for hour in range(24)
    }
    for label in LABELS:
        assert [step for step, of in steps if of == label] == ["judged", "scored"]
    ran = len(models.briefs)
    assert ran > 0

    # Started again: the finished hour keeps its answers, and no agent runs twice.
    await days.run_days(DAYS, "try", opened(session_factory, engine, models))
    again = await _hours(session_factory)
    assert again[LABELS[0], scene.CLOCK] == hours[LABELS[0], scene.CLOCK]
    assert len(models.briefs) == ran


async def test_hours_of_every_day_go_side_by_side_up_to_the_cap(
    session_factory: Sessions,
    engine: sqlalchemy.ext.asyncio.AsyncEngine,
    steps: list[tuple[str, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(days, "HOURS_AT_ONCE", 30)  # more than one day's 24 hours
    going: list[str] = []
    most: list[int] = []
    full = asyncio.Event()

    async def hour(_clock: datetime.datetime, *, run_set: Any, wait: bool, **_kwargs: Any) -> None:
        assert not wait
        going.append(run_set.label)
        most.append(len(going))
        if len(going) == 30:
            assert set(going) == set(LABELS)
            full.set()
        # Only comes once 30 hours are running together.
        await asyncio.wait_for(full.wait(), 5)
        going.remove(run_set.label)

    monkeypatch.setattr(days, "run_hour", hour)

    assert await days.run_days(DAYS, "try", opened(session_factory, engine, StationModels())) == []
    assert (len(most), max(most)) == (48, 30)
    assert len(steps) == 4


async def test_the_agent_runs_of_every_hour_together_stay_under_one_cap(
    session_factory: Sessions,
    engine: sqlalchemy.ext.asyncio.AsyncEngine,
    steps: list[tuple[str, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(days, "RUNS_AT_ONCE", 1)
    await scene.build(session_factory)
    going = most = ran = 0

    async def run_task(*_args: Any, **_kwargs: Any) -> None:
        nonlocal going, most, ran
        going, ran = going + 1, ran + 1
        most = max(most, going)
        async with session_factory() as session:  # gives the other runs time to start
            await session.execute(sqlalchemy.text("SELECT pg_sleep(0.05)"))
        going -= 1
        raise RuntimeError("no answer")

    monkeypatch.setattr(job_run, "run_task", run_task)

    await days.run_days(DAYS[:1], "try", opened(session_factory, engine, StationModels()))

    assert ran > 1
    assert most == 1
    assert len(steps) == 2


async def test_a_day_that_breaks_stops_there_unscored_and_the_other_goes_on(
    session_factory: Sessions,
    engine: sqlalchemy.ext.asyncio.AsyncEngine,
    steps: list[tuple[str, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(days, "HOURS_AT_ONCE", 10)
    ran: list[str] = []

    async def hour(_clock: datetime.datetime, *, run_set: Any, **_kwargs: Any) -> None:
        ran.append(run_set.label)
        if run_set.label == LABELS[0]:
            if ran.count(LABELS[0]) == 1:
                raise RuntimeError("the database went away")
            await asyncio.Event().wait()  # goes on until it is stopped

    monkeypatch.setattr(days, "run_hour", hour)

    async with asyncio.timeout(20):
        broken = await days.run_days(DAYS, "try", opened(session_factory, engine, StationModels()))

    assert broken == [LABELS[0]]
    # The broken day's other hours are stopped, so nothing more is paid for there.
    assert ran.count(LABELS[0]) < 24
    assert ran.count(LABELS[1]) == 24
    assert steps == [("judged", LABELS[1]), ("scored", LABELS[1])]


async def test_only_this_labels_own_finished_replay_hours_are_skipped(
    session_factory: Sessions,
    engine: sqlalchemy.ext.asyncio.AsyncEngine,
    steps: list[tuple[str, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Not an older set's, not a live one's, and not one left "running" by a stopped pod."""
    first = datetime.datetime(2026, 11, 30, 23, tzinfo=datetime.UTC)
    rows = [
        (first, "replay", LABELS[0], "ok"),
        (first + HOUR, "replay", "older-2026-12-01", "ok"),
        (first + 2 * HOUR, "live", None, "ok"),
        (first + 3 * HOUR, "replay", LABELS[0], "running"),
    ]
    await save(
        session_factory,
        tables.AgentHour,
        [
            {
                "hour_id": uuid.uuid4(),
                "clock": clock,
                "run_kind": kind,
                "label": label,
                "status": status,
                "started_at": clock,
            }
            for clock, kind, label, status in rows
        ],
    )
    ran: list[datetime.datetime] = []

    async def hour(clock: datetime.datetime, **_kwargs: Any) -> None:
        ran.append(clock)

    monkeypatch.setattr(days, "run_hour", hour)

    await days.run_days(DAYS[:1], "try", opened(session_factory, engine, StationModels()))

    assert ran == [first + step * HOUR for step in range(1, 24)]
    assert len(steps) == 2


async def _none_finished(_sessions: Any, _label: str) -> set[datetime.datetime]:
    return set()


@pytest.mark.usefixtures("wiring", "steps")
async def test_the_command_searches_each_hour_up_to_its_own_clock_and_judges_after_the_day(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cutoffs: dict[datetime.datetime, datetime.datetime | None] = {}

    async def hour(clock: datetime.datetime, *, tools: Tools, **_kwargs: Any) -> None:
        assert tools.judge_run is None
        backend: Any = tools.search_for(clock)
        cutoffs[clock] = backend._published_before

    monkeypatch.setattr(days, "run_hour", hour)
    monkeypatch.setattr(days, "_finished", _none_finished)
    monkeypatch.setattr(scene, "STATIONS", (1, 2))  # the wiring's stations

    assert await days._main(DAYS, "try") == 0
    assert len(cutoffs) == 48
    assert all(cutoff == clock for clock, cutoff in cutoffs.items())


@pytest.mark.usefixtures("wiring", "steps")
async def test_the_command_exits_1_when_a_day_broke_and_never_logs_the_errors_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def hour(_clock: datetime.datetime, *, run_set: Any, **_kwargs: Any) -> None:
        if run_set.label == LABELS[0]:
            raise RuntimeError(MARKER)

    monkeypatch.setattr(days, "run_hour", hour)
    monkeypatch.setattr(days, "_finished", _none_finished)
    monkeypatch.setattr(scene, "STATIONS", (1, 2))

    with structlog.testing.capture_logs() as logs:
        assert await days._main(DAYS, "try") == 1

    (failed,) = [line for line in logs if line["event"] == "day_failed"]
    assert (failed["label"], failed["error_type"]) == (LABELS[0], "RuntimeError")
    assert not _said_anywhere(logs, MARKER)
