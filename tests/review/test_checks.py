"""Code's checks on a submitted decision: the move, the citations and the numbers."""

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
BRIEF = "Docks: 25. Count at 01:30: 24. Draft move: -4 (target 20). Fill-more anchor: 2."
QUERY_RESULT = '{"id": "q1", "row_count": 1, "columns": ["balance"], "rows": [[19]]}'
WEB_RESULT = '{"results": [{"id": "w1", "title": "Marche du 28 novembre", "highlights": ["14h"]}]}'


def problems(
    decision: Literal["keep", "change"],
    reason: str,
    move: int | None = None,
    given: tuple[str, ...] = (BRIEF, QUERY_RESULT, WEB_RESULT),
    result_ids: tuple[str, ...] = ("q1", "w1"),
) -> list[str]:
    """The check's verdict on one decision for the station above."""
    return checks.answer_problems(
        PlanReviewTask(STATION, BRIEF, system_prompt="", prompt_version="test-1"),
        SubmitDecisionArgs(decision=decision, move=move, reason=reason),
        result_ids=result_ids,
        given=given,
    )


def test_a_keep_with_no_citation_and_no_new_number_passes() -> None:
    assert problems("keep", "Nothing announced near this station. The draft stands.") == []


def test_a_change_that_cites_a_result_and_fits_the_docks_passes() -> None:
    reason = "Returns ran 19 above pick-ups on the last march day [q1]. I take 22, leaving 2."
    assert problems("change", reason, move=-22) == []


def test_a_change_with_no_citation_is_refused() -> None:
    found = problems("change", "A march runs nearby, so I take 22 away.", move=-22)
    assert len(found) == 1
    assert "cite" in found[0]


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


def test_an_id_that_is_not_in_this_run_is_refused_and_named() -> None:
    found = problems("keep", "The last four Tuesdays match the forecast [q7].")
    assert len(found) == 1
    assert "[q7]" in found[0]


def test_one_bracket_may_hold_several_ids() -> None:
    assert problems("keep", "Nothing nearby, and the days match [q1, w1].") == []


@pytest.mark.parametrize("bracket", ["[Q1]", "[q1; w1]", "[source]", "[q01]", "[3]", "[]"])
def test_a_bracket_that_holds_anything_but_ids_is_refused(bracket: str) -> None:
    found = problems("keep", f"The days match the forecast {bracket}.")
    assert len(found) == 1
    assert bracket in found[0]


def test_every_problem_is_reported_at_once() -> None:
    found = problems("change", "I expect 77 riders [q9].", move=5)
    # The move overfills the station, q9 doesn't exist, so nothing real is cited, and 77
    # is nowhere.
    assert len(found) == 4


def test_a_keep_must_not_carry_a_move_and_a_change_must() -> None:
    with pytest.raises(pydantic.ValidationError, match="leave move out"):
        SubmitDecisionArgs(decision="keep", move=0, reason="Fine as it is.")
    with pytest.raises(pydantic.ValidationError, match="needs a move"):
        SubmitDecisionArgs(decision="change", reason="A march [w1].")
    assert SubmitDecisionArgs(decision="keep", move=None, reason="Fine.").move is None


def test_a_move_must_be_a_whole_number_not_text_or_a_fraction() -> None:
    for move in ("-22", 2.5, True):
        with pytest.raises(pydantic.ValidationError):
            SubmitDecisionArgs.model_validate({"decision": "change", "move": move, "reason": "x"})


# --- The number check ---


def unfounded(reason: str, *given: str) -> list[str]:
    """The numbers of `reason` not found in `given`."""
    return checks.unfounded_numbers(reason, given)


def test_a_number_that_is_nowhere_is_reported_as_written() -> None:
    assert unfounded("Returns ran 19 above pick-ups.", "balance: 18") == ["19"]


def test_a_number_from_the_brief_or_a_result_is_found() -> None:
    assert unfounded("It holds 24 of 25 docks and ran 19 over.", BRIEF, QUERY_RESULT) == []


def test_citation_ids_are_not_numbers() -> None:
    assert unfounded("The days match [q3] and nothing is announced [w12].", "no numbers") == []


def test_a_sign_is_ignored_on_both_sides() -> None:
    assert unfounded("The draft takes 4 away, a net of -19.", "move: -4, balance: +19") == []


@pytest.mark.parametrize(
    ("written", "source", "found"),
    [
        ("19", "18.6667", True),  # rounds to 19
        ("19", "19.4", True),
        ("19", "18.4", False),  # rounds to 18
        ("19", "19.6", False),  # rounds to 20
        ("18.7", "18.6667", True),
        ("18.6", "18.6667", False),
        ("18.67", "18.6667", True),
        ("0.5", "0.50", True),
        ("20", "20.0", True),
        ("19", "18.5", True),  # a tie counts either way
        ("18", "18.5", True),
        ("6", "06", True),  # a leading zero, as in a clock time
    ],
)
def test_a_number_is_found_if_a_source_rounds_to_it(written: str, source: str, found: bool) -> None:
    assert (unfounded(f"The figure is {written} here.", f"value {source}") == []) is found


def test_a_time_and_a_date_are_checked_piece_by_piece() -> None:
    assert unfounded("The march starts at 14:00 on 2026-11-28.", "28/11/2026 à 14h00") == []
    assert unfounded("The march starts at 15:30.", "à 14h30") == ["15"]


def test_digits_glued_to_letters_still_count() -> None:
    assert unfounded("It is 300m from the 11e, about 5km out.", "300 metres, Paris 11") == ["5"]


@pytest.mark.parametrize(
    ("written", "source", "found"),
    [
        ("36%", "0.36", True),  # a share shown as a percentage
        ("36 percent", "0.36", True),
        ("36%", "36", True),
        ("36%", "0.367", False),
        ("36.5%", "0.365", True),
        ("36", "0.36", False),  # no percent sign, so not a share
    ],
)
def test_a_percentage_is_also_found_as_a_share(written: str, source: str, found: bool) -> None:
    assert (unfounded(f"That is {written} more.", f"share {source}") == []) is found


@pytest.mark.parametrize(
    ("written", "source", "found"),
    [
        ("1,547", "1547", True),  # English thousands in the reason
        ("1,547", "1 547", True),  # French thousands in a web page, with a plain space
        ("1,547", "1\u202f547", True),  # ... and with the narrow no-break space
        ("1547", "1.547", True),  # European thousands in a web page
        ("1.547", "1547", False),
        ("36.5", "36,5", True),  # a French decimal comma in a web page
        ("36,5", "36.5", True),  # ... or in the reason
        ("1,547", "1 and 547", False),
    ],
)
def test_thousands_and_decimal_marks_are_read_both_ways(
    written: str, source: str, found: bool
) -> None:
    assert (unfounded(f"The count was {written} that day.", f"value {source} here") == []) is found


def test_numbers_packed_in_a_compact_list_are_each_found() -> None:
    assert unfounded("Hours 3 and 4 were empty.", '{"rows":[[3,4]]}') == []


def test_a_number_spelled_as_a_word_is_not_checked() -> None:
    assert unfounded("Two marches run tomorrow.", "no numbers") == []


def test_a_number_worked_out_by_hand_is_refused() -> None:
    # 141 returns and 122 pick-ups are in the result; their difference, 19, is not.
    assert unfounded("Returns ran 19 above pick-ups.", "returns 141, pickups 122") == ["19"]


def test_each_unfounded_number_is_listed_once_in_order() -> None:
    assert unfounded("First 77, then 88, then 77 again.", "none") == ["77", "88"]


def test_the_new_move_and_the_count_it_leaves_may_be_stated() -> None:
    # 22 and 2 (24 - 22) are in no source: they are the decision itself.
    reason = "The march fills this station [w1]. I take 22, leaving 2."
    assert problems("change", reason, move=-22, given=("Count: 24.", WEB_RESULT)) == []
    found = problems(
        "change", "The march [w1] means I take 22, leaving 3.", move=-22, given=("24",)
    )
    assert len(found) == 1
    assert "3" in found[0]


def test_a_keep_gets_no_free_numbers() -> None:
    found = problems("keep", "It should hold 7 bikes.", given=("Count: 24.",))
    assert len(found) == 1
    assert "7" in found[0]
