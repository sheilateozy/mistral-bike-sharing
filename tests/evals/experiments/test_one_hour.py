"""One station's one hour for an experiment: asked once, then read back with its proposal."""

import pytest
import sqlalchemy.ext.asyncio

from tests.agent_job import scene
from tests.agent_job.models import StationModels
from tests.evals.experiments.test_cases import now, tools_of
from velib.evals.experiments import one_hour

type Sessions = sqlalchemy.ext.asyncio.async_sessionmaker[sqlalchemy.ext.asyncio.AsyncSession]


async def test_an_answer_is_paid_for_once_and_read_back_beside_its_proposal(
    session_factory: Sessions, engine: sqlalchemy.ext.asyncio.AsyncEngine
) -> None:
    await scene.build(session_factory)
    chat = StationModels(fail=())
    tools = tools_of(chat, engine)
    question = one_hour.Question("own", scene.FILLS, scene.CLOCK)
    first = await one_hour.ask(session_factory, question, tools=tools, now=now)
    again = await one_hour.ask(session_factory, question, tools=tools, now=now)
    assert first == again
    assert len(chat.briefs) == 1
    assert (first.proposed_direction, first.model) == ("remove_bikes", "scripted-model")
    assert first.proposed_bikes > 0
    assert first.kept
    assert (first.reports, first.searches) == ((), 0)


async def test_an_anomaly_alone_proposes_no_move(
    session_factory: Sessions, engine: sqlalchemy.ext.asyncio.AsyncEngine
) -> None:
    await scene.build(session_factory)
    question = one_hour.Question("own", scene.SURGE, scene.CLOCK)
    answer = await one_hour.ask(
        session_factory, question, tools=tools_of(StationModels(fail=()), engine), now=now
    )
    assert (answer.proposed_direction, answer.proposed_bikes) == (None, 0)
    assert answer.reports == ("ordinary",)
    assert answer.kept


async def test_a_station_on_neither_list_is_an_error_not_a_kept_move(
    session_factory: Sessions, engine: sqlalchemy.ext.asyncio.AsyncEngine
) -> None:
    await scene.build(session_factory)
    question = one_hour.Question("own", scene.CALM, scene.CLOCK)
    with pytest.raises(ValueError, match="neither list"):
        await one_hour.ask(
            session_factory, question, tools=tools_of(StationModels(), engine), now=now
        )
