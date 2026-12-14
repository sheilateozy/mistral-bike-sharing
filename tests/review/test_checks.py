"""Code's checks on a submitted answer: the citation labels, then the task's own checks."""

from typing import Literal

import pydantic
import pytest

from velib.agent.review import checks
from velib.agent.review.plan_review.decision import (
    PlanReviewTask,
    StationDraft,
    SubmitDecisionArgs,
)

# A station with 25 docks holding 24 bikes; the draft takes 4 away.
STATION = StationDraft(station_id=7, docks=25, count_at_0130=24, draft_move=-4)


def problems(
    decision: Literal["keep", "change"],
    reason: str,
    move: int | None = None,
    result_ids: tuple[str, ...] = ("q1", "w1"),
) -> list[str]:
    """The checks' verdict on one plan-review decision for the station above."""
    return checks.answer_problems(
        PlanReviewTask(STATION, "brief", system_prompt="", prompt_version="test-1"),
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

    found = checks.answer_problems(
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
    assert checks.citations("A [q2], b [context, w1], c [junk] and [q2].") == [
        "q2",
        "context",
        "w1",
        "q2",
    ]


# --- The plan review's own checks ---


def test_a_change_that_cites_a_result_and_fits_the_docks_passes() -> None:
    reason = "Returns ran 19 above pick-ups on the last march day [q1]. I take 22, leaving 2."
    assert problems("change", reason, move=-22) == []


@pytest.mark.parametrize("reason", ["A march runs nearby.", "A march runs nearby [context]."])
def test_a_change_that_cites_no_result_is_refused(reason: str) -> None:
    found = problems("change", reason, move=-22)
    assert len(found) == 1
    assert "must cite" in found[0]


@pytest.mark.parametrize(("move", "fits"), [(-24, True), (-25, False), (1, True), (2, False)])
def test_a_move_must_leave_between_zero_bikes_and_a_full_station(move: int, fits: bool) -> None:
    # 24 bikes in 25 docks: the truck can take at most 24 away and bring at most 1.
    found = problems("change", "The march fills this station [w1].", move=move)
    assert (found == []) is fits
    if not fits:
        assert "25" in found[0]
        assert "24" in found[0]


def test_a_change_to_the_drafts_own_move_is_refused() -> None:
    found = problems("change", "The march fills this station [w1].", move=-4)
    assert len(found) == 1
    assert "keep" in found[0]


def test_every_problem_is_reported_at_once() -> None:
    found = problems("change", "I expect 77 riders [q9].", move=5)
    # q9 doesn't exist and the move overfills the station.
    assert len(found) == 2
    assert found[0] == "[q9] is not a result of this run."


def test_a_keep_must_not_carry_a_move_and_a_change_must() -> None:
    with pytest.raises(pydantic.ValidationError, match="move must be null"):
        SubmitDecisionArgs(decision="keep", move=0, reason="Fine as it is.")
    with pytest.raises(pydantic.ValidationError, match="needs a move"):
        SubmitDecisionArgs(decision="change", move=None, reason="A march [w1].")
    assert SubmitDecisionArgs(decision="keep", move=None, reason="Fine.").move is None


def test_a_move_must_be_a_whole_number_not_text_or_a_fraction() -> None:
    for move in ("-22", 2.5, True):
        with pytest.raises(pydantic.ValidationError):
            SubmitDecisionArgs.model_validate({"decision": "change", "move": move, "reason": "x"})
