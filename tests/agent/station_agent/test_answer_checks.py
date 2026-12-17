"""Code's checks on a submitted answer: the citation labels, then the task's own checks."""

from typing import Literal

import pydantic
import pytest

from tests.agent.station_agent.draft_task import DraftTask, StationDraft, SubmitDecisionArgs
from velib.agent.station_agent import answer_checks

# A station with 25 docks holding 24 bikes; the draft takes 4 away.
STATION = StationDraft(station_id=7, docks=25, bikes_now=24, draft_move=-4)


def problems(
    decision: Literal["keep", "change"],
    reason: str,
    move: int | None = None,
    result_ids: tuple[str, ...] = ("q1", "w1"),
) -> list[str]:
    """The checks' verdict on one decision for the station above."""
    return answer_checks.answer_problems(
        DraftTask(STATION, "brief", system_prompt="", prompt_version="test-1"),
        SubmitDecisionArgs(decision=decision, move=move, reason=reason),
        result_ids=result_ids,
    )


def label_problems(reason: str, result_ids: tuple[str, ...] = ("q1", "w1", "w2")) -> list[str]:
    """Only the citation verdict on `reason`, for a keep, which has no checks of its own."""
    return problems("keep", reason, result_ids=result_ids)


def test_a_reason_with_no_brackets_passes() -> None:
    assert label_problems("Nothing announced near this station. The draft stands.") == []


def test_context_is_always_a_label() -> None:
    assert label_problems("It holds 24 bikes [context].", result_ids=()) == []


def test_a_query_label_is_good_only_once_the_run_has_that_result() -> None:
    assert label_problems("Pick-ups fell [q1].", result_ids=("q1",)) == []
    assert label_problems("Pick-ups fell [q1].", result_ids=()) == [
        "[q1] is not a result of this run."
    ]


def test_a_label_that_is_not_in_this_run_is_refused_with_its_name() -> None:
    assert label_problems("The last four Tuesdays match [q4].") == [
        "[q4] is not a result of this run."
    ]


@pytest.mark.parametrize("bracket", ["[q1, w2]", "[q1,w2]", "[context, q1]", "[ w1 , q1 ]"])
def test_one_bracket_may_hold_several_labels_split_by_commas(bracket: str) -> None:
    assert label_problems(f"Nothing nearby, and the days match {bracket}.") == []


def test_each_missing_label_in_a_bracket_is_named() -> None:
    assert label_problems("Quiet [q1, q3, w9].") == [
        "[q3] is not a result of this run.",
        "[w9] is not a result of this run.",
    ]


@pytest.mark.parametrize(
    "bracket", ["[Q1]", "[q1; w1]", "[q1 w1]", "[source]", "[q01]", "[3]", "[]", "[q1,]", "[ctx]"]
)
def test_a_bracket_that_holds_anything_but_labels_is_refused(bracket: str) -> None:
    found = label_problems(f"The days match the forecast {bracket}.")
    assert len(found) == 1
    assert found[0].startswith(f"{bracket} is not a citation.")
    # It shows where a check time goes instead.
    assert "open until 22:00 (checked 12:00) [w6]" in found[0]


def test_numbers_are_not_checked_any_more() -> None:
    assert label_problems("I expect 77 riders, 19 above usual, at 14:00.") == []


def test_every_text_the_task_names_is_checked_and_each_problem_is_listed_once() -> None:
    class TwoReasons:
        """A task stand-in whose answer has two texts to check."""

        def reasons_of(self, answer: pydantic.BaseModel) -> list[str]:
            return ["Fewer riders [q2].", "Same again [q2] and a page [w5]."]

        def problems(self, answer: pydantic.BaseModel) -> list[str]:
            return ["The task's own problem."]

    found = answer_checks.answer_problems(
        TwoReasons(),  # ty: ignore[invalid-argument-type] # stand-in with only the two methods the checks call
        SubmitDecisionArgs(decision="keep", reason="x"),
        result_ids=("q1",),
    )
    assert found == [
        "[q2] is not a result of this run.",
        "[w5] is not a result of this run.",
        "The task's own problem.",
    ]


def test_citations_lists_the_labels_of_well_formed_brackets_in_order() -> None:
    assert answer_checks.citations("A [q2], b [context, w1], c [junk] and [q2].") == [
        "q2",
        "context",
        "w1",
        "q2",
    ]


# --- The task's own checks beside the shared ones ---


def test_every_problem_is_reported_at_once() -> None:
    found = problems("change", "I expect 77 riders [q9].", move=5)
    # q9 doesn't exist and the move overfills the station.
    assert len(found) == 2
    assert found[0] == "[q9] is not a result of this run."
