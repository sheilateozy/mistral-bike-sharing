"""Whole passes of the experiment: each one kept apart by its label, then scored on its own.

The case is station BOTH of the job's scene, with its day cut to the one hour after
the clock. In that hour BOTH starts with 3 bikes and 8 riders want one (all in the
hour's last quarter), so with no move 5 are turned away. The agent with a proposal
keeps the calculation's move; the agent with none moves no bikes.
"""

import asyncio
import dataclasses
import datetime
import json
import pathlib
import uuid
from collections.abc import Mapping, Sequence
from types import MappingProxyType
from typing import Any

import anthropic
import pydantic
import pytest
import sqlalchemy
import sqlalchemy.ext.asyncio

from tests.agent.job import scene
from tests.agent.job.scripted_models import StationModels
from tests.agent.station_agent.fakes import ListedSearch, call, pages, says
from tests.evals.riders_saved.test_score_days import _save_hours
from tests.support.agent_rows import save, station_hour
from velib.agent import tables
from velib.agent.job import run_hour
from velib.agent.station_agent import llm
from velib.agent.station_agent.config import ReviewSettings
from velib.agent.station_agent.prompts import system_message
from velib.agent.station_agent.tools import run_sql
from velib.evals.experiments import cases, one_hour
from velib.evals.experiments.proposal import __main__ as command
from velib.evals.experiments.proposal import task as proposal

type Sessions = sqlalchemy.ext.asyncio.async_sessionmaker[sqlalchemy.ext.asyncio.AsyncSession]

DAY = scene.CLOCK.date()
KEEP = {"decision": "keep", "direction": None, "bikes_needed": None, "by_when": None}
NO_MOVE = {"direction": None, "bikes_needed": 0, "by_when": None}


class EitherAgent:
    """Keeps the proposed move when the agent is given one; with none, moves no bikes."""

    name = "scripted-model"
    settings: Mapping[str, Any] = MappingProxyType({"model": "scripted-model"})

    def __init__(self) -> None:
        self.calls = 0

    async def complete(
        self, messages: Sequence[dict[str, Any]], tools: Sequence[dict[str, Any]], cache_key: str
    ) -> llm.ModelReply:
        """Submit at once, reporting the anomaly when the brief has one."""
        del cache_key
        self.calls += 1
        final = next(tool for tool in tools if tool["function"]["name"] == "submit_decision")
        move_fields = final["function"]["parameters"]["properties"]["move"]["properties"]
        move = KEEP if "decision" in move_fields else NO_MOVE
        brief = str(messages[1]["content"])
        reports = [{"kind": "ordinary", "reason": "Looked at the hours [context]."}]
        answer = {
            "move": move | {"reason": "As the hours say [context]."},
            "reports": reports if "## The anomaly\n" in brief else [],
        }
        return says(call("submit_decision", "c1", **answer))


def tools_of(chat: llm.ChatModel, engine: sqlalchemy.ext.asyncio.AsyncEngine) -> run_hour.Tools:
    return run_hour.Tools(
        model=chat,
        queries=run_sql.QueryRunner(engine, ("asof",)),
        search_for=lambda _clock: ListedSearch(pages("Nothing on")),
    )


def now() -> datetime.datetime:
    return scene.CLOCK + datetime.timedelta(minutes=10)


@pytest.fixture
async def one_hour_case(session_factory: Sessions, monkeypatch: pytest.MonkeyPatch) -> None:
    """The scene, with the case's day cut to the hour after the clock and that hour's riders."""
    monkeypatch.setattr(
        cases.score_days, "day_hour_ends", lambda _day: [scene.CLOCK + cases.score_days.HOUR]
    )
    await scene.build(session_factory)
    end = scene.CLOCK + cases.score_days.HOUR
    await _save_hours(session_factory, [station_hour(scene.BOTH, end, pickups=8, bikes=0)])


@pytest.mark.usefixtures("one_hour_case")
async def test_each_label_finishes_and_scores_on_its_own_runs(
    session_factory: Sessions, engine: sqlalchemy.ext.asyncio.AsyncEngine
) -> None:
    """The run "kept" ends well; "failed" ends on a failed run, which must neither finish it
    nor reach the score of "kept"."""
    await cases.run_day(
        session_factory,
        DAY,
        [scene.BOTH],
        label="kept",
        tools=tools_of(EitherAgent(), engine),
        now=now,
    )
    with pytest.raises(RuntimeError, match="kept failing"):
        await cases.run_day(
            session_factory,
            DAY,
            [scene.BOTH],
            label="failed",
            tools=tools_of(StationModels(), engine),
            now=now,
        )

    kept = await cases.score_day(session_factory, DAY, [scene.BOTH], label="kept")
    # `EitherAgent` is given no proposal here, so it moves no bikes: all 5 are turned away.
    assert (kept.runs, kept.no_move, kept.saved) == (1, 5, 0)

    chat = EitherAgent()
    await cases.run_day(
        session_factory, DAY, [scene.BOTH], label="failed", tools=tools_of(chat, engine), now=now
    )
    assert chat.calls == 1


@pytest.fixture
def experiment(
    one_hour_case: None, database_url: str, monkeypatch: pytest.MonkeyPatch
) -> list[str]:
    """The command on the test database, its one station BOTH, its model `EitherAgent`.

    Gives the keys the Mistral client was built with. Claude can't be reached.
    """
    del one_hour_case
    built: list[str] = []
    chat = EitherAgent()

    def mistral_client(key: Any) -> object:
        built.append(key.get_secret_value())
        return object()

    def no_claude(**_: Any) -> None:
        raise AssertionError("the experiment called Claude")

    async def login_is_narrow(_engine: Any) -> None:
        """The test database's login is a superuser; production's is checked in its own tests."""

    settings = ReviewSettings(
        _env_file=None,  # never the developer's .env
        mistral_api_key=pydantic.SecretStr("mistral-test-key"),
        exa_api_key=pydantic.SecretStr("exa-test-key"),
        llm_database_url=pydantic.SecretStr(database_url),
    )
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setattr(one_hour, "get_review_settings", lambda: settings)
    monkeypatch.setattr(one_hour.check_login, "check_query_login", login_is_narrow)
    monkeypatch.setattr(one_hour.llm, "make_mistral_client", mistral_client)
    monkeypatch.setattr(one_hour.llm, "MistralChatModel", lambda _client: chat)
    monkeypatch.setattr(anthropic, "AsyncAnthropic", no_claude)
    monkeypatch.setattr(command, "DAYS", (DAY,))
    monkeypatch.setattr(command, "development_stations", lambda: [scene.BOTH])
    return built


async def test_both_agents_run_the_day_on_the_agents_own_model_and_are_scored(
    experiment: list[str],
    session_factory: Sessions,
    engine: sqlalchemy.ext.asyncio.AsyncEngine,
    tmp_path: pathlib.Path,
) -> None:
    out = tmp_path / "results.json"
    await asyncio.to_thread(command.main, ["--out", str(out)])

    assert experiment == ["mistral-test-key"]
    async with session_factory() as session:
        found = await session.execute(
            sqlalchemy.select(tables.AgentRun.label, tables.AgentRun.prompt_version)
        )
        versions = dict(found.all())
    assert versions == {
        f"with_proposal-{DAY}": proposal.VERSION,
        f"choosing_alone-{DAY}": system_message.PROMPT_VERSION,
    }

    results = json.loads(out.read_text())
    assert results["turned_away_with_no_moves"] == 5
    # The calculation adds bikes in time for every rider; the other agent moves none.
    with_proposal, alone = results["with_proposal"], results["choosing_alone"]
    assert (with_proposal["saved"], with_proposal["kept"], with_proposal["runs"]) == (5, 1, 1)
    assert (alone["saved"], alone["runs"]) == (0, 1)

    # An hour run again leaves its first run behind, which counts nowhere. Scoring again
    # runs nothing and reads the same.
    await cases.run_one_hour(
        session_factory,
        scene.CLOCK,
        [scene.BOTH],
        label=f"with_proposal-{DAY}",
        tools=dataclasses.replace(
            tools_of(EitherAgent(), engine), task=command.AGENTS["with_proposal"]
        ),
        now=now,
    )
    await asyncio.to_thread(command.main, ["--out", str(out), "--score-only"])
    assert json.loads(out.read_text()) == results
    assert experiment == ["mistral-test-key"]


async def test_the_command_refuses_a_database_with_live_hours(
    experiment: list[str], session_factory: Sessions, tmp_path: pathlib.Path
) -> None:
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
        await asyncio.to_thread(command.main, ["--out", str(tmp_path / "results.json")])
    assert experiment == []
