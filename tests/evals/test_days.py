"""Past days run together: each in order on its own label, then judged and scored, on one set of tools."""

import asyncio
import datetime
import uuid
from typing import Any

import pytest
import sqlalchemy
import sqlalchemy.ext.asyncio

from tests.agent.job import scene
from tests.agent.job.models import StationModels
from tests.agent.review.fakes import ListedSearch, pages
from velib.agent import tables
from velib.agent.job.__main__ import Opened
from velib.agent.job.run import Tools
from velib.agent.review.tools import sql
from velib.evals import days

type Sessions = sqlalchemy.ext.asyncio.async_sessionmaker[sqlalchemy.ext.asyncio.AsyncSession]

HOUR = datetime.timedelta(hours=1)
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
            queries=sql.QueryRunner(engine, ("asof",)),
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
    monkeypatch.setattr(days.write, "write_scores", write)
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


async def test_the_days_go_at_the_same_time_but_each_days_hours_in_order(
    session_factory: Sessions,
    engine: sqlalchemy.ext.asyncio.AsyncEngine,
    steps: list[tuple[str, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    going: set[str] = set()
    order: dict[str, list[datetime.datetime]] = {label: [] for label in LABELS}
    both = asyncio.Event()

    async def hour(clock: datetime.datetime, *, run_set: Any, wait: bool, **_kwargs: Any) -> None:
        assert not wait
        assert run_set.label not in going, "two hours of one day at once"
        going.add(run_set.label)
        order[run_set.label].append(clock)
        if len(going) == len(LABELS):
            both.set()
        # Only comes if the other day is running too.
        await asyncio.wait_for(both.wait(), 5)
        going.remove(run_set.label)

    monkeypatch.setattr(days, "run_hour", hour)

    assert await days.run_days(DAYS, "try", opened(session_factory, engine, StationModels())) == []
    for clocks in order.values():
        assert len(clocks) == 24
        assert clocks == sorted(clocks)
    assert len(steps) == 4


async def test_a_day_that_breaks_stops_there_unscored_and_the_other_goes_on(
    session_factory: Sessions,
    engine: sqlalchemy.ext.asyncio.AsyncEngine,
    steps: list[tuple[str, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ran: list[str] = []

    async def hour(_clock: datetime.datetime, *, run_set: Any, **_kwargs: Any) -> None:
        ran.append(run_set.label)
        if run_set.label == LABELS[0]:
            raise RuntimeError("the database went away")

    monkeypatch.setattr(days, "run_hour", hour)

    broken = await days.run_days(DAYS, "try", opened(session_factory, engine, StationModels()))

    assert broken == [LABELS[0]]
    assert (ran.count(LABELS[0]), ran.count(LABELS[1])) == (1, 24)
    assert steps == [("judged", LABELS[1]), ("scored", LABELS[1])]
