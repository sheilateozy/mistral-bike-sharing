"""Facts placed on the brackets they rest on, by the eval's own rule, and cut into passages."""

import pytest

from velib.web import schemas
from velib.web.hour_view import agent_trace, judge_marks

REASON = "Riders left [q1]. The match ends at 22:00, so returns rise [w1, w2]. No strike was found."


@pytest.mark.parametrize(
    ("claim", "expected"),
    [
        # The next bracket in the claim's own sentence.
        ("Riders left", REASON.index("[q1]")),
        ("The match ends at 22:00", REASON.index("[w1, w2]")),
        ("returns rise", REASON.index("[w1, w2]")),
        # None after it in its sentence, nor before: no bracket.
        ("No strike was found", None),
        ("Not in the reason", None),
    ],
)
def test_a_claim_rests_on_the_next_bracket_of_its_own_sentence(
    claim: str, expected: int | None
) -> None:
    assert judge_marks.bracket_of(claim, REASON) == expected


@pytest.mark.parametrize(
    ("reason", "claim", "bracket"),
    [
        # Between two brackets of one sentence: the one after it, not the one before.
        ("Riders left [q1] and returns rose [q2].", "returns rose", "[q2]"),
        # A full stop inside a number doesn't end the sentence.
        ("It holds 3.5 bikes on average [q1].", "It holds 3", "[q1]"),
    ],
)
def test_a_bracket_between_or_a_decimal_point_keeps_the_eval_s_rule(
    reason: str, claim: str, bracket: str
) -> None:
    assert judge_marks.bracket_of(claim, reason) == reason.index(bracket)


def test_with_no_bracket_after_it_a_claim_rests_on_the_one_before_it() -> None:
    reason = "Returns rose [q1] after the match ended. Then it rained."
    assert judge_marks.bracket_of("after the match ended", reason) == reason.index("[q1]")


def test_a_bracket_holding_anything_but_labels_is_not_a_citation() -> None:
    reason = "Riders left [see above] at noon [q2]."
    assert judge_marks.bracket_of("Riders left", reason) == reason.index("[q2]")


def _claim(text: str, labels: list[str], supported: bool) -> judge_marks.Claim:
    return judge_marks.Claim(text=text, labels=labels, supported=supported, why=f"Why {text}.")


def _fact(claim: judge_marks.Claim) -> schemas.Fact:
    return schemas.Fact(text=claim.text, supported=claim.supported, why=claim.why)


def test_each_fact_goes_to_its_own_reason_and_bracket_and_a_wrong_label_goes_nowhere() -> None:
    move = "Riders left [q1]. Riders left again [q2]."
    report = "Riders left [q3]."
    first = _claim("Riders left", ["q1"], True)
    again = _claim("Riders left again", ["q2"], False)
    # The same words as the move's first fact: the report's, since it comes after.
    reported = _claim("Riders left", ["q3"], True)
    wrong = _claim("Riders left", ["q9"], False)
    placed = judge_marks.place([move, report], [first, again, reported, wrong])
    assert placed[0].on == {
        move.index("[q1]"): [_fact(first)],
        move.index("[q2]"): [_fact(again)],
    }
    assert placed[1].on == {report.index("[q3]"): [_fact(reported)]}
    assert placed[0].unsourced == placed[1].unsourced == {}


def test_a_failed_fact_with_no_label_ends_its_own_passage_with_no_labels() -> None:
    reason = "Riders left [q1]. No strike was found."
    failed = _claim("No strike was found", [], False)
    backed = _claim("Riders left", ["q1"], True)
    placed = judge_marks.place([reason], [backed, failed])
    assert agent_trace.passages(reason, {"q1": 1}, placed[0]) == [
        schemas.Passage(
            text="Riders left",
            citations=[schemas.Citation(label="q1", seq=1)],
            facts=[_fact(backed)],
        ),
        schemas.Passage(text=". No strike was found", citations=[], facts=[_fact(failed)]),
        schemas.Passage(text=".", citations=[]),
    ]


def test_a_context_bracket_shows_only_when_a_fact_resting_on_it_failed() -> None:
    reason = "The station has 20 docks [context]. It is near a school [context]."
    docks = _claim("The station has 20 docks", ["context"], False)
    school = _claim("It is near a school", ["context"], True)
    placed = judge_marks.place([reason], [docks, school])
    assert agent_trace.passages(reason, {}, placed[0]) == [
        schemas.Passage(
            text="The station has 20 docks",
            citations=[schemas.Citation(label="context", seq=None)],
            facts=[_fact(docks)],
        ),
        schemas.Passage(text=". It is near a school.", citations=[]),
    ]


def test_a_report_repeating_a_phrase_the_move_cited_keeps_its_own_fact() -> None:
    move = "The station is empty [q1]. Riders will come back at 18:00 [q2]."
    report = "The station is empty [q1], and 4 bikes never left it [q1]."
    in_move = _claim("The station is empty", ["q1"], True)
    back = _claim("Riders will come back at 18:00", ["q2"], True)
    in_report = _claim("The station is empty", ["q1"], False)
    bikes = _claim("4 bikes never left it", ["q1"], False)
    placed = judge_marks.place([move, report], [in_move, back, in_report, bikes])
    assert placed[0].on == {
        move.index("[q1]"): [_fact(in_move)],
        move.index("[q2]"): [_fact(back)],
    }
    assert placed[1].on == {
        report.index("[q1]"): [_fact(in_report)],
        report.rindex("[q1]"): [_fact(bikes)],
    }
