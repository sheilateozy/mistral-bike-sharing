"""The agent without a proposal: the same run, with nothing of the calculation's move in it."""

import datetime
import json
from typing import Any

import pytest
import sqlalchemy.ext.asyncio

from tests.agent_job import scene
from tests.agent_job.models import StationModels
from tests.review.fakes import ListedSearch, pages
from tests.review.station.factories import anomaly_facts, station_facts
from velib.agent import tables
from velib.agent.evals import no_proposal
from velib.agent.job import run
from velib.agent.review import sql
from velib.agent.review.station import answer as station_answer
from velib.agent.review.station.facts import StationFacts
from velib.agent.review.station.task import StationTask

type Sessions = sqlalchemy.ext.asyncio.async_sessionmaker[sqlalchemy.ext.asyncio.AsyncSession]

OWN = {"direction": "remove_bikes", "bikes_needed": 9, "by_when": "14:00", "reason": "Full [q1]."}


def answer(**move: Any) -> dict[str, Any]:
    """The arguments of `submit_decision` as the free agent sends them."""
    return {"move": OWN | move, "reports": [], "note_for_next_run": None}


@pytest.mark.parametrize("facts", [station_facts(), anomaly_facts()])
def test_nothing_the_agent_reads_mentions_a_proposal(facts: StationFacts) -> None:
    """One mention left in would hand this agent the calculation's move, or ask it to keep one."""
    task = no_proposal.NoProposalTask(facts)
    reads = task.system_prompt + task.brief + json.dumps(task.final_tool)
    words = ("propos", "calculation", "keep the", "kept", "sized on")
    assert [word for word in words if word in reads] == []
    assert "propos" not in json.dumps(task.lookup_tools)
    assert '"keep"' not in json.dumps(task.final_tool)


def test_the_agent_still_gets_every_other_fact_and_tool() -> None:
    facts = station_facts()
    real, free = StationTask(facts), no_proposal.NoProposalTask(facts)
    missing = [line for line in real.brief.splitlines() if line not in free.brief.splitlines()]
    assert missing == [
        "## The proposed move",
        "Remove 6 bikes by 15:00.",
        next(line for line in missing if line.startswith("Timestral's forecast of pick-ups")),
        "- Move: remove 4 bikes by 13:00. You changed the proposed move.",
    ]
    assert "Pick-ups average" in free.brief
    assert "- Move: remove 4 bikes by 13:00." in free.brief
    assert free.lookup_tools == real.lookup_tools
    assert free.prompt_version != real.prompt_version


def test_the_agents_own_move_is_saved_as_it_gave_it() -> None:
    facts = station_facts()
    task = no_proposal.NoProposalTask(facts)
    sent = task.answer_type.model_validate(answer())
    assert task.problems(sent) == []
    again = task.answer_type.model_validate(sent.model_dump(mode="json"))
    move = station_answer.final_move(facts, again)
    assert (move.direction, move.bikes_needed, move.by_when) == ("remove_bikes", 9, "14:00")


def test_a_move_that_does_not_fit_is_still_refused() -> None:
    # 18 bikes in 20 docks: 2 free docks.
    task = no_proposal.NoProposalTask(station_facts())
    (too_many,) = task.problems(
        task.answer_type.model_validate(answer(direction="add_bikes", bikes_needed=3))
    )
    assert "at most 2 bikes" in too_many
    (no_time,) = task.problems(task.answer_type.model_validate(answer(by_when=None)))
    assert no_time == "With bikes_needed above 0, move.by_when must be filled."


def test_a_passage_changed_in_the_real_instructions_is_noticed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(no_proposal.prompt, "instructions", lambda _fired: "Rewritten.")
    with pytest.raises(ValueError, match="the agent's text changed"):
        no_proposal.instructions(anomaly_fired=False)


async def test_a_case_with_a_failed_run_is_not_scored(
    session_factory: Sessions, engine: sqlalchemy.ext.asyncio.AsyncEngine
) -> None:
    """A failed run saves the calculation's move: scoring it would credit this agent with it."""
    await scene.build(session_factory)
    await run.run_hour(
        scene.CLOCK,
        stations=scene.STATIONS,
        sessions=session_factory,
        tools=run.Tools(
            model=StationModels(fail=(scene.BOTH,)),
            queries=sql.QueryRunner(engine, ("asof",)),
            search_for=lambda _clock: ListedSearch(pages("Nothing on")),
        ),
        run_set=run.RunSet(tables.RunKind.REPLAY, "free"),
        now=lambda: scene.CLOCK + datetime.timedelta(minutes=10),
        wait=False,
    )
    case = no_proposal.Case(scene.BOTH, scene.CLOCK.date())
    with pytest.raises(ValueError, match="gave its own answer"):
        await no_proposal.score_case(session_factory, case, label="free")
