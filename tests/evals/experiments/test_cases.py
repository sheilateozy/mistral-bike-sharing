"""A whole day for an experiment: every hour run once well, and nothing else scored."""

import datetime
import uuid
from collections.abc import Sequence
from typing import Any

import pytest
import sqlalchemy
import sqlalchemy.ext.asyncio

from tests.agent.job import scene
from tests.agent.job.scripted_models import StationModels
from tests.agent.station_agent.fakes import ListedSearch, pages
from tests.support.agent_rows import save
from velib.agent import tables
from velib.agent.job import run_hour
from velib.agent.station_agent import llm
from velib.agent.station_agent.tools import run_sql
from velib.evals.experiments import cases

type Sessions = sqlalchemy.ext.asyncio.async_sessionmaker[sqlalchemy.ext.asyncio.AsyncSession]

DAY = scene.CLOCK.date()


class FailsFirst(StationModels):
    """Fails its first `failures` calls, then answers as `StationModels` does."""

    def __init__(self, failures: int) -> None:
        super().__init__(fail=())
        self.calls = 0
        self._failures = failures

    async def complete(
        self, messages: Sequence[dict[str, Any]], tools: Sequence[dict[str, Any]], cache_key: str
    ) -> llm.ModelReply:
        """Fail the first calls, then answer as a station's model does."""
        self.calls += 1
        if self.calls <= self._failures:
            raise llm.ModelCallFailed("No reply.")
        return await super().complete(messages, tools, cache_key)


def tools_of(chat: llm.ChatModel, engine: sqlalchemy.ext.asyncio.AsyncEngine) -> run_hour.Tools:
    return run_hour.Tools(
        model=chat,
        queries=run_sql.QueryRunner(engine, ("asof",)),
        search_for=lambda _clock: ListedSearch(pages("Nothing on")),
    )


def now() -> datetime.datetime:
    return scene.CLOCK + datetime.timedelta(minutes=10)


@pytest.fixture
def one_hour(monkeypatch: pytest.MonkeyPatch) -> None:
    """A day of one hour, the scene's."""
    monkeypatch.setattr(
        cases.score_days, "day_hour_ends", lambda _day: [scene.CLOCK + cases.score_days.HOUR]
    )


@pytest.mark.usefixtures("one_hour")
async def test_a_failed_run_is_run_again_and_a_finished_hour_never_is(
    session_factory: Sessions, engine: sqlalchemy.ext.asyncio.AsyncEngine
) -> None:
    await scene.build(session_factory)
    chat = FailsFirst(1)
    for _ in range(2):  # the second pass finds the hour finished
        await cases.run_day(
            session_factory, DAY, [scene.BOTH], label="own", tools=tools_of(chat, engine), now=now
        )
    assert chat.calls == 2
    async with session_factory() as session:
        sources = await session.scalars(sqlalchemy.select(tables.StationDecision.source))
        assert list(sources) == ["agent"]


@pytest.mark.usefixtures("one_hour")
async def test_an_hour_that_keeps_failing_stops_the_pass_and_is_not_scored(
    session_factory: Sessions, engine: sqlalchemy.ext.asyncio.AsyncEngine
) -> None:
    """A failed run saves no move: scoring it would count against the agent."""
    await scene.build(session_factory)
    chat = FailsFirst(99)
    with pytest.raises(RuntimeError, match="kept failing"):
        await cases.run_day(
            session_factory, DAY, [scene.BOTH], label="own", tools=tools_of(chat, engine), now=now
        )
    assert chat.calls == cases.TRIES
    with pytest.raises(ValueError, match="gave its own answer"):
        await cases.score_day(session_factory, DAY, [scene.BOTH], label="own")


async def test_a_database_with_live_hours_is_refused(session_factory: Sessions) -> None:
    await cases.check_throwaway(session_factory)
    await save(
        session_factory,
        tables.AgentHour,
        [
            {
                "hour_id": uuid.uuid4(),
                "clock": scene.CLOCK,
                "run_kind": "live",
                "status": "missed",
                "started_at": now(),
            }
        ],
    )
    with pytest.raises(ValueError, match="live hours"):
        await cases.check_throwaway(session_factory)
