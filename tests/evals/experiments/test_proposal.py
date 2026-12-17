"""The agent with a proposed move: the calculation's move, and the run that keeps or changes it."""

import json
from typing import Any

import pydantic
import pytest

from tests.agent.review.station.factories import anomaly_facts, station_facts
from velib.agent.review import model
from velib.agent.review.station.answer import final_move
from velib.agent.review.station.facts import StationFacts
from velib.agent.review.station.task import StationTask
from velib.evals.experiments.cases import DayScore
from velib.evals.experiments.proposal import __main__ as command
from velib.evals.experiments.proposal import calculation, task

KEEP = {"decision": "keep", "direction": None, "bikes_needed": None, "by_when": None}
CHANGE = {"decision": "change", "direction": "add_bikes", "bikes_needed": 2, "by_when": "now"}


def answer(move: dict[str, Any]) -> dict[str, Any]:
    """The arguments of `submit_decision` as this agent sends them."""
    return {"move": move | {"reason": "x [context]."}, "reports": [], "note_for_next_run": None}


# --- The calculation ---


def bikes_needed(bikes: int, direction: calculation.Direction, at_step: int, **flows: Any) -> int:
    """The calculation's size in 20 docks."""
    return calculation.bikes_needed(bikes, 20, direction, at_step, **flows)


def test_the_size_is_the_fewest_bikes_with_the_fewest_turned_away() -> None:
    # 18 bikes, +2 an hour: 24 by the end, 4 over the docks.
    flows = {"pickups": [1.0] * 3, "returns": [3.0] * 3}
    assert bikes_needed(18, "remove_bikes", 1, **flows) == 4
    # Moved only from the second hour, the same 4 still do.
    assert bikes_needed(18, "remove_bikes", 2, **flows) == 4


def test_the_size_can_be_zero() -> None:
    assert bikes_needed(10, "remove_bikes", 1, pickups=[1.0] * 3, returns=[1.0] * 3) == 0


def facts_with(
    full: list[float], empty: list[float], returns: float, pickups: float, **changes: Any
) -> StationFacts:
    """The example facts, with each hour's chances and the same average riders every hour."""
    facts = station_facts(**changes)
    steps = [
        step.model_copy(
            update={
                "chance_full": one,
                "chance_empty": other,
                "pickups_average": pickups,
                "returns_average": returns,
            }
        )
        for step, one, other in zip(facts.steps, full, empty, strict=True)
    ]
    return facts.model_copy(update={"steps": steps})


@pytest.mark.parametrize(
    ("facts", "proposed"),
    [
        # It may fill in the second hour. At 14:00 to 15:00 the 18 bikes become 20 (one
        # rider finds no dock), then +3 an hour for two hours: 6 to take away at 15:00.
        (facts_with([0, 0.3, 0.4], [0, 0, 0], 4, 1), ("remove_bikes", 6, "15:00")),
        # It may do both, and emptying is likelier: 2 bikes, -2 an hour, 4 short.
        (facts_with([0.1, 0, 0], [0.2, 0, 0], 1, 3, bikes_now=2), ("add_bikes", 4, "14:00")),
        # The same chance of both: emptying comes first.
        (facts_with([0, 0.2, 0], [0.2, 0, 0], 1, 3, bikes_now=2), ("add_bikes", 4, "14:00")),
        # Already full: now.
        (facts_with([0, 0.3, 0], [0, 0, 0], 1, 0, bikes_now=20), ("remove_bikes", 3, "now")),
        # It may fill, but no bikes help.
        (facts_with([0.3, 0, 0], [0, 0, 0], 1, 1), (None, 0, None)),
        # Neither side is likely.
        (facts_with([0, 0, 0], [0, 0, 0], 4, 1), (None, 0, None)),
        # Not on the list: a run only for its anomaly.
        (anomaly_facts(), (None, 0, None)),
    ],
)
def test_the_proposed_move(
    facts: StationFacts, proposed: tuple[str | None, int, str | None]
) -> None:
    found = calculation.propose(facts)
    assert (found.direction, found.bikes_needed, found.by_when) == proposed


# --- The agent that gets it ---


def test_the_agent_gets_the_move_and_every_fact_and_tool_the_real_one_gets() -> None:
    facts = station_facts()
    real, own = StationTask(facts), task.ProposalTask(facts)
    added = [line for line in own.brief.splitlines() if line not in real.brief.splitlines()]
    assert added[0] == "## The proposed move"
    assert "which the proposed move was sized on" in added[2]
    gone = [line for line in real.brief.splitlines() if line not in own.brief.splitlines()]
    assert len(gone) == 1  # the averages line, which says what the move was sized on
    assert own.lookup_tools == real.lookup_tools
    assert own.prompt_version != real.prompt_version
    assert "Keep the proposed move, or change it." in own.system_prompt
    assert '"keep"' in json.dumps(own.final_tool)


def test_a_kept_move_is_saved_as_the_proposed_one_and_a_changed_one_as_sent() -> None:
    own = task.ProposalTask(station_facts())
    kept = own.answer_type.model_validate(answer(KEEP))
    assert own.problems(kept) == []
    move = final_move(own.answer_type.model_validate(kept.model_dump(mode="json")))
    assert move.bikes_needed > 0
    assert (move.direction, move.bikes_needed, move.by_when) == (
        own.proposal.direction,
        own.proposal.bikes_needed,
        own.proposal.by_when,
    )
    changed = final_move(own.answer_type.model_validate(answer(CHANGE)))
    assert (changed.direction, changed.bikes_needed, changed.by_when) == ("add_bikes", 2, "now")


def test_a_keep_with_other_numbers_is_refused() -> None:
    own = task.ProposalTask(station_facts())
    with pytest.raises(pydantic.ValidationError, match="proposed move"):
        own.answer_type.model_validate(answer(CHANGE | {"decision": "keep"}))


def test_a_passage_changed_in_the_real_instructions_is_noticed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(task.prompt, "instructions", lambda _fired: "Rewritten.")
    with pytest.raises(ValueError, match="the agent's text changed"):
        task.instructions(anomaly_fired=False)


# --- The comparison ---


def test_the_comparison_adds_up_each_agents_days() -> None:
    def day(runs: int, saved: float, half: float) -> DayScore:
        return DayScore(runs=runs, no_move=100, saved=saved, saved_at_half=half)

    found = command.summary(
        {
            "with_proposal": [day(3, 40, 30), day(4, 50, 35)],
            "choosing_alone": [day(3, 60, 31), day(5, 80, 33)],
        },
        kept=6,
    )
    assert found["turned_away_with_no_moves"] == 200
    assert found["with_proposal"] == {"runs": 7, "saved": 90, "saved_at_half": 65, "kept": 6}
    assert found["choosing_alone"] == {"runs": 8, "saved": 140, "saved_at_half": 64}


@pytest.mark.parametrize(
    ("saved", "half", "met"), [(91, 66, True), (140, 64, False), (80, 70, False), (90, 65, False)]
)
def test_the_result_says_whether_it_met_the_rule_set_before_the_runs(
    saved: float, half: float, met: bool
) -> None:
    def days(saved: float, half: float) -> list[DayScore]:
        return [DayScore(runs=1, no_move=100, saved=saved, saved_at_half=half)]

    found = command.summary(
        {"with_proposal": days(90, 65), "choosing_alone": days(saved, half)}, kept=1
    )
    assert found["met_the_rule"] is met
    assert ("isn't proof" in found["verdict"]) is not met


def test_the_experiment_runs_on_the_agents_own_model() -> None:
    assert model.MODEL == "mistral-large-4-0"
