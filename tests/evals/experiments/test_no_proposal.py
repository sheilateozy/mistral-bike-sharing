"""The agent without a proposal: the same run, with nothing of the calculation's move in it."""

import json
from typing import Any

import pytest

from tests.agent.review.station.factories import anomaly_facts, station_facts
from velib.agent.review import model
from velib.agent.review.station import answer as station_answer
from velib.agent.review.station.facts import StationFacts
from velib.agent.review.station.task import StationTask
from velib.evals.experiments.cases import CaseScore
from velib.evals.experiments.no_proposal import __main__ as command
from velib.evals.experiments.no_proposal import task as no_proposal

OWN = {"direction": "remove_bikes", "bikes_needed": 9, "by_when": "14:00", "reason": "Full [q1]."}


def answer(**move: Any) -> dict[str, Any]:
    """The arguments of `submit_decision` as this agent sends them."""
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
    real, own = StationTask(facts), no_proposal.NoProposalTask(facts)
    missing = [line for line in real.brief.splitlines() if line not in own.brief.splitlines()]
    assert missing == [
        "## The proposed move",
        "Remove 6 bikes by 15:00.",
        next(line for line in missing if line.startswith("Timestral's forecast of pick-ups")),
        "- Move: remove 4 bikes by 13:00. You changed the proposed move.",
    ]
    assert "Pick-ups average" in own.brief
    assert "- Move: remove 4 bikes by 13:00." in own.brief
    assert own.lookup_tools == real.lookup_tools
    assert own.prompt_version != real.prompt_version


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


def test_the_comparison_adds_up_each_agents_repeats() -> None:
    """Two repeats: 10 riders turned away with no move at each case, 4 with the calculation's."""
    score = lambda left: CaseScore(runs=3, no_move=10, turned_away={"code": 4, "agent": left})
    found = command.summary(
        {
            "with_proposal": [[score(4)] * 5, [score(3)] * 5],
            "no_proposal": [[score(8)] * 5, [score(2)] * 5],
        }
    )
    assert found["calculation_total"] == 30
    assert found["agents"]["with_proposal"]["totals"] == [30, 35]
    assert found["agents"]["no_proposal"]["saved_by_case"][0] == [2, 8]
    assert found["agents"]["no_proposal"]["spread"] == [10, 40]
    assert found["agents"]["no_proposal"]["average_total"] == 25


def test_the_experiment_runs_on_the_agents_own_model_unless_told() -> None:
    """Claude is only for a run that names it: the agent is built on Mistral Large."""
    assert model.MODEL == "mistral-large-4-0"
    with pytest.raises(SystemExit):
        command.main(["--out", "x.json", "--model", "another"])
