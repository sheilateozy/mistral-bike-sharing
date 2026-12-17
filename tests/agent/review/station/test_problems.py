"""The station task's own checks on an answer: only that its parts fit together."""

from typing import Any

import pytest

from tests.agent.review.station.factories import anomaly_facts, station_facts
from velib.agent.review.checks import answer_problems
from velib.agent.review.station.facts import Proposal
from velib.agent.review.station.task import StationTask


def problems(
    reports: list[dict[str, Any]] | None = None,
    *,
    anomaly: bool = False,
    note: str | None = None,
    **move: Any,
) -> list[str]:
    """The task's verdict on one answer for 18 bikes in 20 docks (room: 18 out, 2 in)."""
    task = StationTask(anomaly_facts() if anomaly else station_facts())
    fields = {"decision": "keep", "direction": None, "bikes_needed": None, "by_when": None}
    fields |= {"reason": "Fine [context]."} | move
    answer = task.answer_type.model_validate(
        {"move": fields, "reports": reports or [], "note_for_next_run": note}
    )
    return task.problems(answer)


def report(kind: str) -> dict[str, Any]:
    """One report of `kind`."""
    return {"kind": kind, "reason": "Seen [q1]."}


def test_a_plain_keep_passes() -> None:
    assert problems() == []


def test_a_keep_that_repeats_codes_proposal_is_accepted_as_a_keep() -> None:
    # Code proposes taking 6 away by 15:00.
    assert problems(direction="remove_bikes", bikes_needed=6, by_when="15:00") == []


@pytest.mark.parametrize(
    "move",
    [
        {"direction": None, "bikes_needed": 0, "by_when": None},  # as the schema says for 0
        {"direction": "remove_bikes", "bikes_needed": 0, "by_when": None},  # as code holds it
    ],
)
def test_a_keep_that_repeats_a_proposal_of_no_bikes_is_accepted(move: dict[str, Any]) -> None:
    # Code proposes removing bikes, but no number of bikes helps.
    task = StationTask(
        station_facts(proposal=Proposal(direction="remove_bikes", bikes_needed=0, by_when=None))
    )
    fields = {"decision": "keep", "reason": "Fine [context]."} | move
    answer = task.answer_type.model_validate(
        {"move": fields, "reports": [], "note_for_next_run": None}
    )

    assert task.problems(answer) == []


@pytest.mark.parametrize(
    "move",
    [
        {"direction": "remove_bikes", "bikes_needed": 7, "by_when": "15:00"},
        {"direction": "add_bikes", "bikes_needed": 6, "by_when": "15:00"},
        {"direction": "remove_bikes", "bikes_needed": 6, "by_when": "now"},
        {"bikes_needed": 6},  # only part of the proposal
        # Beyond the room to add (2): still only the one question.
        {"direction": "add_bikes", "bikes_needed": 3, "by_when": "now"},
    ],
)
def test_a_keep_with_numbers_that_differ_from_the_proposal_asks_which_is_meant(
    move: dict[str, Any],
) -> None:
    (found,) = problems(**move)
    assert found == (
        "You sent keep with move.direction, move.bikes_needed and move.by_when that differ "
        "from the proposed move (remove 6 bikes by 15:00): which do you mean, keep (leave the "
        "three null) or change (send the numbers you want)?"
    )


def test_a_change_needs_a_number() -> None:
    found = problems(decision="change", direction="remove_bikes", by_when="now")
    assert len(found) == 1
    assert "move.bikes_needed" in found[0]


def test_a_change_to_zero_needs_nothing_else() -> None:
    assert problems(decision="change", bikes_needed=0) == []


@pytest.mark.parametrize("missing", ["direction", "by_when"])
def test_a_change_above_zero_needs_a_direction_and_a_deadline(missing: str) -> None:
    found = problems(
        decision="change",
        direction=None if missing == "direction" else "remove_bikes",
        bikes_needed=4,
        by_when=None if missing == "by_when" else "now",
    )
    assert len(found) == 1
    assert f"move.{missing}" in found[0]


@pytest.mark.parametrize(
    ("direction", "bikes", "fits"),
    [("remove_bikes", 18, True), ("add_bikes", 2, True), ("add_bikes", 3, False)],
)
def test_the_number_must_fit_the_room_in_its_direction(
    direction: str, bikes: int, fits: bool
) -> None:
    found = problems(decision="change", direction=direction, bikes_needed=bikes, by_when="now")
    assert (found == []) is fits
    if not fits:
        assert len(found) == 1
        assert "move.bikes_needed" in found[0]
        assert "2" in found[0]


def test_a_removal_must_fit_the_bikes_there_are() -> None:
    task = StationTask(station_facts(bikes_now=3))  # room: 3 out, 17 in
    answer = task.answer_type.model_validate(
        {
            "move": {
                "decision": "change",
                "direction": "remove_bikes",
                "bikes_needed": 5,
                "by_when": "now",
                "reason": "x",
            },
            "reports": [],
            "note_for_next_run": None,
        }
    )
    (found,) = task.problems(answer)
    assert "move.bikes_needed" in found
    assert "3" in found


def test_an_anomaly_run_needs_a_report() -> None:
    task = StationTask(anomaly_facts())
    good = task.answer_type.model_validate(
        {
            "move": {
                "decision": "keep",
                "direction": None,
                "bikes_needed": None,
                "by_when": None,
                "reason": "x",
            },
            "reports": [report("ordinary")],
            "note_for_next_run": None,
        }
    )
    # The answer model refuses an empty list first; this is the check behind it.
    (found,) = task.problems(good.model_copy(update={"reports": []}))
    assert "reports" in found
    assert problems([report("ordinary")], anomaly=True) == []


def test_nothing_else_is_checked() -> None:
    # No look-up, no citation, a large change: still nothing to say about how it fits.
    found = problems(
        [report("other")], decision="change", direction="remove_bikes", bikes_needed=18,
        by_when="16:00", reason="Take them all.",
    )  # fmt: skip
    assert found == []


def _words(count: int) -> str:
    """`count` words, with citation labels that don't count as words."""
    return "Bikes [context] " + " ".join(["pile"] * (count - 1)) + " [q1, w2]."


# The agent is told 150 words for the note; code refuses only above 170, since a model
# can't count its own words exactly. A refusal names the told limit. A reason's length
# is an instruction only: code refuses none (owner, 16 Dec 2026).


def test_the_note_is_refused_only_above_170_words() -> None:
    assert problems(note=_words(170)) == []
    assert problems(note="") == []
    (found,) = problems(note=_words(171))
    assert "note_for_next_run has 171 words" in found
    assert "at most 150" in found


def test_no_reason_is_refused_for_its_length_with_or_without_a_report() -> None:
    long = report("other") | {"reason": _words(500)}
    assert problems(reason=_words(500)) == []
    assert problems([report("other")], reason=_words(500)) == []
    assert problems([report("other"), long], reason=_words(33)) == []


def test_a_label_in_the_note_is_never_refused_real_or_made_up() -> None:
    task = StationTask(station_facts())
    answer = task.answer_type.model_validate(
        {
            "move": {"decision": "keep", "direction": None, "bikes_needed": None,
                     "by_when": None, "reason": "Fine [q1]."},
            "reports": [],
            "note_for_next_run": "No strike [w9]; market [q1, context] until 13:30 [q77].",
        }
    )  # fmt: skip
    assert answer_problems(task, answer, result_ids={"q1"}) == []


def test_the_note_s_words_are_counted_after_its_labels_are_taken_out() -> None:
    labelled = " ".join(f"word{n} [q{n + 1}]" for n in range(170))
    assert problems(note=labelled) == []
    (found,) = problems(note=_words(171))
    assert "label" not in found


def test_a_number_beyond_the_capacity_is_refused_in_the_prompt_s_words() -> None:
    (found,) = problems(decision="change", direction="add_bikes", bikes_needed=3, by_when="now")
    assert found == (
        "move.bikes_needed is 3, which doesn't fit the station's capacity: you can add at most "
        "2 bikes now (18 bikes and 2 free docks)."
    )
    assert "room" not in found
