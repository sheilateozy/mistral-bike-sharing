"""The station task's own checks on an answer: only that its parts fit together."""

from typing import Any

import pytest

from tests.review.station.factories import anomaly_facts, station_facts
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


def report(kind: str, count: int | None = None) -> dict[str, Any]:
    """One report of `kind`."""
    return {"kind": kind, "faulty_bikes_count": count, "reason": "Seen [q1]."}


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
        "from code's proposal (remove 6 bikes by 15:00): which do you mean, keep (leave the "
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


def test_a_faulty_bikes_count_goes_only_with_faulty_bikes() -> None:
    assert problems([report("faulty_bikes", 3), report("faulty_bikes")]) == []
    found = problems([report("station_fault", 2)])
    assert len(found) == 1
    assert "faulty_bikes_count" in found[0]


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


# The agent is told 150, 60 and 80 words; code refuses only above 170, 70 and 92,
# since a model can't count its own words exactly. A refusal names the told limit.


def test_the_note_is_refused_only_above_170_words() -> None:
    assert problems(note=_words(170)) == []
    assert problems(note="") == []
    (found,) = problems(note=_words(171))
    assert "note_for_next_run has 171 words" in found
    assert "at most 150" in found


def test_the_move_s_reason_is_refused_only_above_70_words_without_its_labels() -> None:
    assert problems(reason=_words(70)) == []
    (found,) = problems(reason=_words(71))
    assert "move.reason has 71 words" in found
    assert "at most 60" in found


def test_with_a_report_the_move_s_reason_is_refused_only_above_32_words() -> None:
    # The agent is told 25; code refuses only above 32, counted without the labels.
    assert problems([report("other")], reason=_words(32)) == []
    (found,) = problems([report("other")], reason=_words(33))
    assert "move.reason has 33 words" in found
    assert "at most 25" in found


def test_with_no_report_the_move_s_reason_keeps_its_own_limit() -> None:
    assert problems(reason=_words(33)) == []
    assert problems(reason=_words(70)) == []


def test_a_report_s_reason_is_refused_only_above_92_words_without_its_labels() -> None:
    long = report("other") | {"reason": _words(93)}
    assert problems([report("other") | {"reason": _words(92)}]) == []
    (found,) = problems([report("other"), long])
    assert "Report 2's reason has 93 words" in found
    assert "at most 80" in found
