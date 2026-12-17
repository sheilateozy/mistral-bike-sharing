"""The move the job saves: from an accepted answer, from code alone, and its deadline."""

import datetime
from typing import Any

import pytest

from tests.agent.review.station.factories import CLOCK, anomaly_facts, station_facts
from velib.agent.review.station.answer import (
    DecisionAnswer,
    Move,
    deadline_of,
    fallback_move,
    final_move,
    strip_citations,
)
from velib.agent.review.station.task import StationTask

FACTS = station_facts()  # code proposes taking 6 away by 15:00


def answer(
    reports: list[dict[str, Any]] | None = None, note: str | None = None, **move: Any
) -> DecisionAnswer:
    """An answer checked by this run's own answer model."""
    fields = {"decision": "keep", "direction": None, "bikes_needed": None, "by_when": None}
    fields |= {"reason": "Nothing nearby [context]."} | move
    return StationTask(FACTS).answer_type.model_validate(
        {"move": fields, "reports": reports or [], "note_for_next_run": note}
    )


def test_a_keep_saves_codes_proposal_with_the_agents_reason_and_reports() -> None:
    report = {"kind": "station_fault", "reason": "Its count is frozen [q1]."}
    saved = final_move(FACTS, answer([report], note="No strike today [w1]."))
    assert saved.model_dump() == {
        "decision": "keep",
        "direction": "remove_bikes",
        "bikes_needed": 6,
        "by_when": "15:00",
        "reason": "Nothing nearby [context].",
        "reports": [report],
        "note_for_next_run": "No strike today.",
        "source": "agent",
    }


def test_a_keep_that_repeats_the_proposal_saves_the_proposal() -> None:
    repeated = answer(direction="remove_bikes", bikes_needed=6, by_when="15:00")
    assert final_move(FACTS, repeated) == final_move(FACTS, answer())


def test_a_change_saves_the_agents_own_move() -> None:
    saved = final_move(
        FACTS,
        answer(decision="change", direction="remove_bikes", bikes_needed=9, by_when="now"),
    )
    assert (saved.decision, saved.direction, saved.bikes_needed, saved.by_when) == (
        "change",
        "remove_bikes",
        9,
        "now",
    )


def test_a_change_to_zero_bikes_saves_no_direction_and_no_deadline() -> None:
    saved = final_move(
        FACTS,
        answer(decision="change", direction="remove_bikes", bikes_needed=0, by_when="14:00"),
    )
    assert (saved.bikes_needed, saved.direction, saved.by_when) == (0, None, None)


def test_a_keep_of_a_proposal_of_zero_bikes_saves_no_direction() -> None:
    facts = station_facts(proposal={"direction": "add_bikes", "bikes_needed": 0, "by_when": None})
    assert (final_move(facts, answer()).direction, final_move(facts, answer()).by_when) == (
        None,
        None,
    )


def test_a_change_with_no_number_cannot_be_saved() -> None:
    with pytest.raises(ValueError, match="no bikes_needed did not pass the checks"):
        final_move(FACTS, answer(decision="change"))


def test_the_fallback_is_codes_proposal_with_nothing_from_the_agent() -> None:
    assert fallback_move(FACTS) == Move(
        decision=None,
        direction="remove_bikes",
        bikes_needed=6,
        by_when="15:00",
        reason=None,
        reports=[],
        note_for_next_run=None,
        source="fallback",
    )


def test_the_fallback_for_an_anomaly_only_station_is_no_move() -> None:
    saved = fallback_move(anomaly_facts())
    assert (saved.direction, saved.bikes_needed, saved.by_when, saved.source) == (
        None,
        0,
        None,
        "fallback",
    )


@pytest.mark.parametrize(
    ("by_when", "hours"), [("now", 0), ("14:00", 0), ("15:00", 1), ("16:00", 2)]
)
def test_a_deadline_is_the_clock_or_the_start_of_the_hour_named(by_when: str, hours: int) -> None:
    assert deadline_of(FACTS, by_when) == CLOCK + datetime.timedelta(hours=hours)


def test_no_deadline_stays_none_and_a_time_not_offered_is_refused() -> None:
    assert deadline_of(FACTS, None) is None
    with pytest.raises(ValueError, match="17:00"):
        deadline_of(FACTS, "17:00")


@pytest.mark.parametrize(
    ("written", "stripped"),
    [
        ("Pick-ups fell to 0 [q2].", "Pick-ups fell to 0."),
        (
            "It holds 18 bikes [context], and a march [q1, w3] runs.",
            "It holds 18 bikes, and a march runs.",
        ),
        ("[w1] A march starts at 15:00.", "A march starts at 15:00."),
        ("Quiet [ q1 ,w2 ] and dry [context] .", "Quiet and dry."),
        ("No labels here.", "No labels here."),
        ("A list [1, 2] stays [note].", "A list [1, 2] stays [note]."),
        # Any way of listing labels: words, other marks, ranges, upper case.
        ("Trips rose [q2 and w1].", "Trips rose."),
        ("Trips rose [q2, w1, and w3].", "Trips rose."),
        ("Trips rose [q2 to q4] and [q2-4].", "Trips rose and."),
        ("Pages [w1 & w2] [w1/w2] [w1 w2] [w1 \u2014 w2] [w1;w2] agree.", "Pages agree."),
        ("It filled [Q2] at [W1, W5] by [Context].", "It filled at by."),
        ("It filled [q2,] fast.", "It filled fast."),
        # The gap becomes one space, so no two words are glued together.
        ("Trips rose[q2]and fell.", "Trips rose and fell."),
        # A bracket of words, or of words and labels, stays.
        ("It lasts [about 30 minutes] and [see q2].", "It lasts [about 30 minutes] and [see q2]."),
    ],
)
def test_strip_citations_takes_out_every_label_and_tidies_the_spaces(
    written: str, stripped: str
) -> None:
    assert strip_citations(written) == stripped


@pytest.mark.parametrize(
    ("note", "saved"),
    [
        (
            "No strike today [w1]; market until 13:30 [q2, context].",
            "No strike today; market until 13:30.",
        ),
        ("Made up [q99].", "Made up."),
        ("[q1]", None),  # nothing left but a label
        ("A list [1, 2] stays.", "A list [1, 2] stays."),
        (None, None),
    ],
)
def test_the_note_is_saved_without_its_labels(note: str | None, saved: str | None) -> None:
    assert final_move(FACTS, answer(note=note)).note_for_next_run == saved
