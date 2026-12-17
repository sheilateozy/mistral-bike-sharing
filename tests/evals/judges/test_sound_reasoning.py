"""Sound: does the run's move and each report follow from what the agent was given and found?"""

import dataclasses
import hashlib
import json
from typing import Any

import pydantic
import pytest

from tests.evals.judges.test_groundedness import ANSWER, CLOCK, MESSAGES, RUN, _call, _run, _tool
from velib.agent.station_agent.prompts.system_message import LOOKUP_TOOLS
from velib.evals.judges import ask_claude, sound_reasoning
from velib.evals.judges.sound_reasoning import Crowd, SoundVerdict, Verdict
from velib.evals.saving import score_rows

NO_CROWD = Crowd(
    event="none", times="none", people="neither", bikes="no clear effect", supports="neither"
)
SOUND = SoundVerdict(
    crowd=NO_CROWD,
    move=Verdict(verdict="sound", reasons="The concert [w1] is new and near."),
    reports=Verdict(verdict="sound", reasons="Nothing points to a problem [q1]."),
)
BAD = Verdict(verdict="not_sound", reasons="Check 6 fails: a quiet hour [q2].")
LONG = "x" * 20_000


class _Judge:
    """Gives `outcomes` in turn (an exception is raised) and keeps each request."""

    def __init__(self, *outcomes: object) -> None:
        self.outcomes = list(outcomes) or [SOUND]
        self.requests: list[ask_claude.Request[Any]] = []

    async def ask[AnswerT: pydantic.BaseModel](
        self, request: ask_claude.Request[AnswerT]
    ) -> ask_claude.Reply[AnswerT]:
        """The next outcome."""
        self.requests.append(request)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return ask_claude.Reply(outcome, ask_claude.Usage(30_000, 1_500, 0, 0))  # ty: ignore[invalid-argument-type] # scripted


def test_the_instructions_are_the_judges_word_for_word() -> None:
    """The judge's own text; its version names it in every row."""
    assert sound_reasoning.INSTRUCTIONS.startswith(
        "You check the reasoning of an AI agent that advises a bike-share operator. Each hour,"
    )
    assert sound_reasoning.INSTRUCTIONS.endswith(
        "The reader has never seen these checks: say what went wrong in plain words, and never "
        'write a check number or a turn number. If the verdict is "not_sound", start with the '
        'mistake that decides it. If the verdict is "sound", say what makes the decision right, '
        "in the same plain words."
    )
    # The agent chooses the move: no move is proposed to it, and none is kept or changed.
    for gone in ("proposed move", "kept move", "changed move", "keeps or changes"):
        assert gone not in sound_reasoning.INSTRUCTIONS
    assert "in at most 3 short sentences" in sound_reasoning.INSTRUCTIONS
    for heading in (
        "# Checks for the move",
        "# Checks for reports",
        "# Checks for the whole run",
        "# What must not count",
        "# Examples",
        "# Your answer",
    ):
        assert f"\n\n{heading}\n\n" in sound_reasoning.INSTRUCTIONS
    told = sound_reasoning.INSTRUCTIONS
    # Two verdicts, apart; filing no report is a decision too.
    assert "Give one verdict for the move and one for the reports. They are apart" in told
    assert "Filing no report is a decision too." in told
    assert "- move: checks 1 to 5. reports: checks 6 and 7." in told
    assert "in at most 3 short sentences" in told
    # The example of the count stuck at 3 is gone.
    assert "stuck at 3" not in told
    assert sound_reasoning.PROMPT_VERSION == "judge-2026-12-17.9"


async def test_one_call_sends_the_instructions_then_the_runs_own_saved_instructions() -> None:
    judge = _Judge()

    await sound_reasoning.judge(_run(), judge)

    (request,) = judge.requests
    assert (request.model, request.effort, request.max_tokens) == (
        "claude-sonnet-5-5",
        "high",
        16_000,
    )
    assert request.answer_type is SoundVerdict
    # The run's saved instructions, not today's, and last, so they are cached.
    assert request.system == (
        sound_reasoning.INSTRUCTIONS,
        "<agent_instructions>\nTHE AGENT'S INSTRUCTIONS\n</agent_instructions>\n\n"
        + sound_reasoning.agent_tools(_run()),
    )


async def test_the_run_is_sent_whole_and_in_the_order_it_happened() -> None:
    thinking = [{"type": "thinking", "thinking": [{"type": "text", "text": "Check trips."}]}]
    messages = [
        *MESSAGES[:2],
        {**MESSAGES[2], "content": [*thinking, {"type": "text", "text": "Now the query."}]},
        _tool("a1", "query_data", {"id": "q1", "rows": [[LONG]]}),
        *MESSAGES[4:],
        {"role": "assistant", "content": "", "tool_calls": [_call("a4", "submit", ANSWER)]},
        _tool("a4", "submit", {"accepted": True}),
    ]
    judge = _Judge()

    await sound_reasoning.judge(_run(messages=messages), judge)

    sent = judge.requests[0].user
    assert sent.startswith("<run>\n")
    assert sent.endswith("\n</run>")
    in_order = [
        "The station holds 4 bikes of 20.",
        "Check trips.",
        "Now the query.",
        '"query": "SELECT 12"',
        LONG,
        '"query": "concert"',
        "Doors open at 20:00.",
        "Metro strike on line 4.",
        "column nope does not exist",
        ANSWER["move"]["reason"],
        ANSWER["reports"][0]["reason"],
    ]
    places = [sent.index(part) for part in in_order]
    assert places == sorted(places)
    # Each result carries its label; the failed call has none, only its error.
    assert 'label="q1"' in sent
    assert 'labels="w1, w2"' in sent
    assert "<error>" in sent
    # The run's own instructions go in the system prompt only.
    assert "THE AGENT'S INSTRUCTIONS" not in sent


async def test_the_judge_is_not_told_what_happened_after_or_whether_the_run_was_live() -> None:
    judge = _Judge()

    await sound_reasoning.judge(_run(), judge)

    sent = judge.requests[0].user
    for kept in ("replay", "trace-read-a", str(RUN), CLOCK.isoformat()):
        assert kept not in sent


@pytest.mark.parametrize(
    ("verdict", "value"),
    [
        (SOUND, 1),
        (SOUND.model_copy(update={"move": BAD}), 0),
        (SOUND.model_copy(update={"reports": BAD}), 0),
    ],
    ids=["both-sound", "move-not-sound", "reports-not-sound"],
)
async def test_one_trace_judge_row_per_run_1_only_when_both_are_sound(
    verdict: SoundVerdict, value: int
) -> None:
    saved = {
        "The concert [w1] is new and near.": "The concert is new and near.",
        "Nothing points to a problem [q1].": "Nothing points to a problem.",
        "Check 6 fails: a quiet hour [q2].": "Check 6 fails: a quiet hour.",
    }
    found = await sound_reasoning.judge(_run(), _Judge(verdict))

    assert score_rows.trace_judge(_run(), found) == score_rows.EvalRow(
        "trace_judge",
        "replay",
        "trace-read-a",
        value,
        {
            # Saved without their labels ([w1], [q2]).
            "move": {"verdict": verdict.move.verdict, "reasons": saved[verdict.move.reasons]},
            "reports": {
                "verdict": verdict.reports.verdict,
                "reasons": saved[verdict.reports.reasons],
            },
            "judge_prompt_version": sound_reasoning.PROMPT_VERSION,
        },
        agent_run_id=RUN,
        clock=CLOCK,
        judged_by="claude-sonnet-5-5",
    )


async def test_a_cut_off_answer_is_asked_once_more_and_a_refusal_means_no_verdict() -> None:
    judge = _Judge(ask_claude.CutOff("max_tokens"), SOUND)
    assert (await sound_reasoning.judge(_run(), judge)).verdict == SOUND
    assert len(judge.requests) == 2

    with pytest.raises(ask_claude.CallFailed, match="refused"):
        await sound_reasoning.judge(_run(), _Judge(ask_claude.Refused("cyber")))


def test_crowd_then_move_then_reports_each_with_the_verdict_before_the_reasons_all_required() -> (
    None
):
    schema = SoundVerdict.model_json_schema()
    one = Verdict.model_json_schema()

    assert list(schema["properties"]) == ["crowd", "move", "reports"]
    assert schema["required"] == ["crowd", "move", "reports"]
    # Where the crowd goes comes before which way that moves bikes, and that before what it supports.
    assert list(Crowd.model_json_schema()["properties"]) == [
        *("event", "times", "people", "bikes", "supports")
    ]
    assert list(one["properties"]) == ["verdict", "reasons"]
    assert one["required"] == ["verdict", "reasons"]
    assert one["properties"]["verdict"]["enum"] == ["sound", "not_sound"]


def test_check_4_asks_for_the_facts_direction_first_then_compares_it_with_the_move() -> None:
    check = next(
        line for line in sound_reasoning.INSTRUCTIONS.splitlines() if line.startswith("4. ")
    )

    assert check.index("brings bikes to this station or takes them away") < check.index(
        "Then compare"
    )
    assert "in which of the 3 hours" in check
    # Worked out from where riders start and end, not taken from the agent's own words.
    assert "people leaving a place near the station take bikes from it" in check
    assert "not from the agent's own account" in check


def test_the_reasons_field_repeats_the_limit_and_the_no_numbers_rule() -> None:
    """Older rows ignored the prompt's limit, so the schema says it again."""
    told = Verdict.model_json_schema()["properties"]["reasons"]["description"]

    for rule in ("at most 3 short sentences", "check number", "turn number"):
        assert rule in told
    assert "proposed move" not in told


# Each prompt version's exact words: the instructions and the answer schema. A wording
# change fails here until it gets a new PROMPT_VERSION and its own line.
WORDING = {
    "judge-2026-12-16.5": "f0169db6c398c34d2162a43bda9d1b1bd34899152565dd363172a978f9e1b9f0",
    "judge-2026-12-16.6": "5d237468f86f181ead2ac13b31b737781c729008ca7f24e22adca346385cc7e4",
    "judge-2026-12-17.7": "1cebc97ea662de47807d0fe1b36b79a3e0ee7adf6bb8ae44ab0f5c7017a0371f",
    "judge-2026-12-17.8": "f3455661d3d93996beb9833a9b47ff7a897dc37e87663c4a03505f76a75de247",
    "judge-2026-12-17.9": "768c23a123e579953b2433a58b2cc7f98598d767251e26efab4b0bce0598c0cd",
}


def test_the_judge_reads_what_the_agent_was_told_about_every_table() -> None:
    """The run's own saved tools, less the one it answers with; today's for a run with none."""
    for tool in LOOKUP_TOOLS:
        assert tool["function"]["description"] in sound_reasoning.agent_tools(_run())

    then = {"type": "function", "function": {"name": "query_data", "description": "Old tables."}}
    answer = {"type": "function", "function": {"name": "submit_decision", "description": "Answer."}}
    old_run = dataclasses.replace(_run(), tools=[then, answer])
    assert sound_reasoning.agent_tools(old_run) == (
        "<agent_tools>\n## query_data\n\nOld tables.\n</agent_tools>"
    )


def test_any_change_to_the_wording_needs_a_new_prompt_version() -> None:
    told = "\n".join(
        (sound_reasoning.INSTRUCTIONS, json.dumps(SoundVerdict.model_json_schema(), sort_keys=True))
    )

    assert WORDING.get(sound_reasoning.PROMPT_VERSION) == hashlib.sha256(told.encode()).hexdigest()


def test_the_reasons_name_evidence_in_words_never_by_its_label() -> None:
    """Reasons show on every card, so no source label; a sound verdict says what makes it right."""
    assert "Cite labels" not in sound_reasoning.INSTRUCTIONS
    assert (
        "Never write a source label such as [q2] or [w1]: name the evidence in words, such as "
        "'the station's trips since 14:00' or 'a news page about the march'."
    ) in sound_reasoning.INSTRUCTIONS
    assert (
        'If the verdict is "sound", say what makes the decision right'
        in sound_reasoning.INSTRUCTIONS
    )
    told = Verdict.model_json_schema()["properties"]["reasons"]["description"]
    assert "label" not in told.replace("source label", "")
    assert "never write a source label" in told.lower()


@pytest.mark.parametrize(
    ("written", "saved"),
    [
        ("Trips rose since 14:00 [q2].", "Trips rose since 14:00."),
        ("A march [w1, w5, w13] closes the road.", "A march closes the road."),
        (
            "The chance of empty is 10% [context], so it holds.",
            "The chance of empty is 10%, so it holds.",
        ),
        ("Two pages [w2][w4] and a count [q9; q13].", "Two pages and a count."),
        ("Pages [w1-w3] agree.", "Pages agree."),
        ("Trips rose [q2 and w1].", "Trips rose."),
        ("Trips rose[q2]and fell.", "Trips rose and fell."),
        ("[Q2] The station filled.", "The station filled."),
        # A bracket that holds words stays.
        ("It lasts [about 30 minutes] only.", "It lasts [about 30 minutes] only."),
        ("Nothing to cut.", "Nothing to cut."),
    ],
)
def test_a_saved_verdict_loses_any_bracket_of_labels_only(written: str, saved: str) -> None:
    """A safety net: the label goes with the space before it; the verdict is never refused."""
    verdict = SoundVerdict(
        crowd=NO_CROWD,
        move=Verdict(verdict="sound", reasons=written),
        reports=Verdict(verdict="not_sound", reasons=written),
    )
    found = sound_reasoning.Judgement(verdict, 0.0)

    details = score_rows.trace_judge(_run(), found).details

    assert details is not None
    assert (details["move"]["reasons"], details["reports"]["reasons"]) == (saved, saved)
    assert (details["move"]["verdict"], details["reports"]["verdict"]) == ("sound", "not_sound")
