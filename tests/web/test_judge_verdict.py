"""The trace judge's verdicts as the page reads them: a saved row's source labels go."""

import pytest

from velib.web.hour_view import judge_verdict


@pytest.mark.parametrize(
    ("written", "shown"),
    [
        (
            "The march is real [w1, w5, w13], so more bikes help.",
            "The march is real, so more bikes help.",
        ),
        ("Bikes were low [q2]. The count says so [context].", "Bikes were low. The count says so."),
        ("Odd spacing [ q2 ,w3 ] here.", "Odd spacing here."),
        # A range of labels is labels too, with a hyphen or an en dash.
        ("Nothing in the searches [w16-w25] says so.", "Nothing in the searches says so."),
        ("Seen [w1\u2013w5, q2] here.", "Seen here."),
        # Brackets that hold anything else, and the rest of the text, stay as written.
        ("A range [2, 4] and [see above] stay.", "A range [2, 4] and [see above] stay."),
        # A bracket that starts with a label but holds anything else stays too.
        ("See [w1, see above] here.", "See [w1, see above] here."),
        ("A [w1-well] word.", "A [w1-well] word."),
        ("Cut [w5-] short.", "Cut [w5-] short."),
        ("Twice [w1-w5-w9] over.", "Twice [w1-w5-w9] over."),
        ("No labels at all.", "No labels at all."),
        # Line breaks stay, and a reason never opens with a stray space.
        ("Line one\n[w1] Line two.", "Line one\n Line two."),
        ("[q1] Opens with one.", "Opens with one."),
    ],
)
def test_the_reasons_lose_brackets_of_labels_alone(written: str, shown: str) -> None:
    move, _ = judge_verdict.judgement({"verdict": "sound", "reasons": written})
    assert move.reasons == shown


def test_both_verdicts_of_a_newer_row_lose_them() -> None:
    move, reports = judge_verdict.judgement(
        {
            "move": {"verdict": "not_sound", "reasons": "Wrong place [w2]."},
            "reports": {"verdict": "sound", "reasons": "Filed [q1, q3]."},
        }
    )
    assert (move.reasons, reports and reports.reasons) == ("Wrong place.", "Filed.")
