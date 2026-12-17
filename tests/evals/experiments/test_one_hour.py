"""One station's one hour for an experiment: asked once, then read back."""

import contextlib
import pathlib
import uuid
from unittest import mock

import pydantic
import pytest
import sqlalchemy
import sqlalchemy.ext.asyncio

from tests.agent.job import scene
from tests.agent.job.scripted_models import StationModels
from tests.evals.experiments.test_cases import FailsFirst, now, tools_of
from tests.support.agent_rows import save
from velib.agent import tables
from velib.agent.station_agent import llm
from velib.evals.experiments import cases, one_hour

type Sessions = sqlalchemy.ext.asyncio.async_sessionmaker[sqlalchemy.ext.asyncio.AsyncSession]


async def test_an_answer_is_paid_for_once_and_read_back(
    session_factory: Sessions, engine: sqlalchemy.ext.asyncio.AsyncEngine
) -> None:
    await scene.build(session_factory)
    chat = StationModels(fail=(), move_reason="Own answer [context].")
    tools = tools_of(chat, engine)
    question = one_hour.Question("own", scene.FILLS, scene.CLOCK)
    first = await one_hour.ask(session_factory, question, tools=tools, now=now)
    again = await one_hour.ask(session_factory, question, tools=tools, now=now)
    assert first == again
    assert len(chat.briefs) == 1
    assert (first.model, first.reason) == ("scripted-model", "Own answer [context].")
    assert (first.reports, first.searches) == ((), 0)


async def test_a_station_with_only_an_anomaly_gets_an_answer_too(
    session_factory: Sessions, engine: sqlalchemy.ext.asyncio.AsyncEngine
) -> None:
    await scene.build(session_factory)
    question = one_hour.Question("own", scene.SURGE, scene.CLOCK)
    answer = await one_hour.ask(
        session_factory, question, tools=tools_of(StationModels(fail=()), engine), now=now
    )
    assert (answer.net, answer.reports) == (-1, ("ordinary",))


async def test_a_station_that_is_not_listed_is_an_error_not_an_answer(
    session_factory: Sessions, engine: sqlalchemy.ext.asyncio.AsyncEngine
) -> None:
    await scene.build(session_factory)
    question = one_hour.Question("own", scene.CALM, scene.CLOCK)
    with pytest.raises(ValueError, match="got no run"):
        await one_hour.ask(
            session_factory, question, tools=tools_of(StationModels(), engine), now=now
        )


async def test_a_failed_run_is_never_read_back_as_an_answer(
    session_factory: Sessions, engine: sqlalchemy.ext.asyncio.AsyncEngine
) -> None:
    """A failed run saves a move too, but not one the agent chose."""
    await scene.build(session_factory)
    failing = tools_of(FailsFirst(cases.TRIES), engine)
    works = tools_of(StationModels(fail=(), move_reason="Own answer [context]."), engine)
    question = one_hour.Question("own", scene.FILLS, scene.CLOCK)
    with pytest.raises(RuntimeError, match="kept failing"):
        await one_hour.ask(session_factory, question, tools=failing, now=now)
    answer = await one_hour.ask(session_factory, question, tools=works, now=now)
    assert answer.reason == "Own answer [context]."


async def test_each_label_gets_its_own_answer_at_the_same_station_and_hour(
    session_factory: Sessions, engine: sqlalchemy.ext.asyncio.AsyncEngine
) -> None:
    await scene.build(session_factory)
    for label in ("first", "second"):
        answer = await one_hour.ask(
            session_factory,
            one_hour.Question(label, scene.FILLS, scene.CLOCK),
            tools=tools_of(StationModels(fail=(), move_reason=f"{label} [context]."), engine),
            now=now,
        )
        assert answer.reason == f"{label} [context]."


async def test_one_question_without_an_answer_does_not_stop_the_others(
    session_factory: Sessions, engine: sqlalchemy.ext.asyncio.AsyncEngine
) -> None:
    await scene.build(session_factory)
    good, failing = (
        tools_of(chat, engine) for chat in (StationModels(fail=()), FailsFirst(cases.TRIES))
    )
    questions = [
        (one_hour.Question("no run", scene.CALM, scene.CLOCK), good),
        (one_hour.Question("keeps failing", scene.FILLS, scene.CLOCK), failing),
        (one_hour.Question("fills", scene.FILLS, scene.CLOCK), good),
    ]
    assert list(await one_hour.ask_all(session_factory, questions, at_once=1)) == ["fills"]


async def test_a_result_with_unanswered_questions_is_saved_and_ends_as_failed(
    tmp_path: pathlib.Path,
) -> None:
    out = tmp_path / "result.json"
    with pytest.raises(SystemExit, match="no answer"):
        await one_hour.save(out, {"unanswered": ["calm"]})
    assert "calm" in out.read_text()


@pytest.mark.parametrize(
    ("name", "planted", "refused"),
    [
        ("backfill", False, None),
        ("backfill", True, "plant a fault only"),
        ("a_planted_copy", True, "plant a fault only"),
        ("cases_planted", True, None),
        ("cases_planted", False, "nothing else runs"),
    ],
)
async def test_a_planted_fault_stays_in_a_copy_of_its_own(
    session_factory: Sessions,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    planted: bool,
    refused: str | None,
) -> None:
    """The averages of later hours count the fault, so no other test may read it."""
    monkeypatch.setattr(
        one_hour.sqlalchemy.func, "current_database", lambda: sqlalchemy.literal(name)
    )
    with pytest.raises(ValueError, match=refused) if refused else contextlib.nullcontext():
        await one_hour.check_database(session_factory, planted=planted)


async def test_no_experiment_opens_a_database_with_live_hours(
    session_factory: Sessions, database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATABASE_URL", database_url)
    hour = {"hour_id": uuid.uuid4(), "clock": scene.CLOCK, "run_kind": "live"}
    await save(
        session_factory, tables.AgentHour, [hour | {"status": "missed", "started_at": now()}]
    )
    with pytest.raises(ValueError, match="live hours"):
        async with one_hour.open_sessions():
            pass


@pytest.mark.parametrize("same", [True, False])
async def test_the_agent_must_read_the_database_its_brief_comes_from(
    session_factory: Sessions, database_url: str, monkeypatch: pytest.MonkeyPatch, same: bool
) -> None:
    """Else a planted fault would be in the brief and not in what the agent looks up."""
    other = sqlalchemy.make_url(database_url).set(database="postgres")
    url = database_url if same else other.render_as_string(hide_password=False)
    settings = mock.Mock(
        llm_database_url=pydantic.SecretStr(url),
        exa_api_key=pydantic.SecretStr("none"),
        mistral_api_key=pydantic.SecretStr("none"),
    )
    monkeypatch.setattr(one_hour, "get_review_settings", lambda: settings)
    monkeypatch.setattr(one_hour.check_login, "check_query_login", mock.AsyncMock())
    expected = (
        contextlib.nullcontext() if same else pytest.raises(ValueError, match="two databases")
    )
    with expected:
        async with one_hour.open_tools(llm.MODEL, session_factory):
            pass
