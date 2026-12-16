"""Sound: does the run's move and each report follow from what the agent was given and found?"""

from typing import Any

import pydantic
import pytest

from tests.agent_evals.test_grounding import ANSWER, CLOCK, MESSAGES, RUN, _call, _run, _tool
from velib.agent.evals import claude, eval_rows, trace_judge
from velib.agent.evals.trace_judge import SoundVerdict

SOUND = SoundVerdict(verdict="sound", reasons="The concert [w1] is new and near.")
LONG = "x" * 20_000


class _Judge:
    """Gives `outcomes` in turn (an exception is raised) and keeps each request."""

    def __init__(self, *outcomes: object) -> None:
        self.outcomes = list(outcomes) or [SOUND]
        self.requests: list[claude.Request[Any]] = []

    async def ask[AnswerT: pydantic.BaseModel](
        self, request: claude.Request[AnswerT]
    ) -> claude.Reply[AnswerT]:
        """The next outcome."""
        self.requests.append(request)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return claude.Reply(outcome, claude.Usage(30_000, 1_500, 0, 0))  # ty: ignore[invalid-argument-type] # scripted


def test_the_instructions_are_the_specs_word_for_word() -> None:
    """The spec's own text; its version names it in every row."""
    assert trace_judge.INSTRUCTIONS.startswith(
        "You check the reasoning of an AI agent that advises a bike-share operator. Each hour,"
    )
    assert trace_judge.INSTRUCTIONS.endswith(
        'If the verdict is "not_sound", name the check that fails, and the step where it went '
        "wrong first."
    )
    for heading in (
        "# Checks for a changed move",
        "# Check for a kept move",
        "# Checks for reports",
        "# Checks for the whole run",
        "# What must not count",
        "# Examples",
        "# Your answer",
    ):
        assert f"\n\n{heading}\n\n" in trace_judge.INSTRUCTIONS
    assert trace_judge.PROMPT_VERSION.startswith("judge-")


async def test_one_call_sends_the_instructions_then_the_runs_own_saved_instructions() -> None:
    judge = _Judge()

    await trace_judge.judge(_run(), judge)

    (request,) = judge.requests
    assert (request.model, request.effort, request.max_tokens) == (
        "claude-sonnet-5-5",
        "high",
        16_000,
    )
    assert request.answer_type is SoundVerdict
    # The run's saved instructions, not today's, and last, so they are cached.
    assert request.system == (
        trace_judge.INSTRUCTIONS,
        "<agent_instructions>\nTHE AGENT'S INSTRUCTIONS\n</agent_instructions>",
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

    await trace_judge.judge(_run(messages=messages), judge)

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
        ANSWER["note_for_next_run"],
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

    await trace_judge.judge(_run(), judge)

    sent = judge.requests[0].user
    for kept in ("replay", "trace-read-a", str(RUN), CLOCK.isoformat()):
        assert kept not in sent


@pytest.mark.parametrize(
    ("verdict", "value"), [(SOUND, 1), (SoundVerdict(verdict="not_sound", reasons="x"), 0)]
)
async def test_one_trace_judge_row_per_run(verdict: SoundVerdict, value: int) -> None:
    found = await trace_judge.judge(_run(), _Judge(verdict))

    assert eval_rows.trace_judge(_run(), found) == eval_rows.EvalRow(
        "trace_judge",
        "replay",
        "trace-read-a",
        value,
        {
            "verdict": verdict.verdict,
            "reasons": verdict.reasons,
            "judge_prompt_version": trace_judge.PROMPT_VERSION,
        },
        agent_run_id=RUN,
        clock=CLOCK,
        judged_by="claude-sonnet-5-5",
    )


async def test_a_cut_off_answer_is_asked_once_more_and_a_refusal_means_no_verdict() -> None:
    judge = _Judge(claude.CutOff("max_tokens"), SOUND)
    assert (await trace_judge.judge(_run(), judge)).verdict == SOUND
    assert len(judge.requests) == 2

    with pytest.raises(claude.CallFailed, match="refused"):
        await trace_judge.judge(_run(), _Judge(claude.Refused("cyber")))


def test_the_verdict_comes_before_the_reasons_and_both_are_required() -> None:
    schema = SoundVerdict.model_json_schema()

    assert list(schema["properties"]) == ["verdict", "reasons"]
    assert schema["required"] == ["verdict", "reasons"]
    assert schema["properties"]["verdict"]["enum"] == ["sound", "not_sound"]


def test_check_3_asks_for_the_facts_direction_first_then_compares_it_with_the_change() -> None:
    check = next(line for line in trace_judge.INSTRUCTIONS.splitlines() if line.startswith("3. "))

    assert check.index("brings bikes to this station or takes them away") < check.index(
        "Then compare"
    )
    assert "in which of the 3 hours" in check
    # Worked out from where riders start and end, not taken from the agent's own words.
    assert "people leaving a place near the station take bikes from it" in check
    assert "not from the agent's own account" in check
    assert trace_judge.PROMPT_VERSION == "judge-2026-12-16.3"
