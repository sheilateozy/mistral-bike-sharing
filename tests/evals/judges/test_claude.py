"""The judges' one way to call Claude: what is sent, and how each kind of failure comes back."""

import types
from typing import Any

import anthropic
import httpx2
import pydantic
import pytest

from velib.evals.judges import claude


class Verdict(pydantic.BaseModel):
    """A judge's answer, as the call's structured output."""

    verdict: str
    reasons: str


def _response(stop_reason: str, parsed: object = None) -> types.SimpleNamespace:
    """A reply of `messages.parse()`, with fixed usage."""
    usage = types.SimpleNamespace(
        input_tokens=1000,
        output_tokens=200,
        cache_read_input_tokens=3000,
        cache_creation_input_tokens=0,
    )
    return types.SimpleNamespace(stop_reason=stop_reason, parsed_output=parsed, usage=usage)


class _Messages:
    """The client's `messages`: records what is sent, gives `outcome` (raised if an exception)."""

    def __init__(self, outcome: object) -> None:
        self.outcome = outcome
        self.sent: list[dict[str, Any]] = []

    async def parse(self, **sent: Any) -> object:
        """Record the call; give or raise the outcome (the next one, if a list)."""
        self.sent.append(sent)
        outcome = self.outcome.pop(0) if isinstance(self.outcome, list) else self.outcome
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


def _asker(outcome: object) -> tuple[claude.AnthropicAsker, _Messages]:
    """A real asker on a fake client whose every call ends in `outcome`."""
    messages = _Messages(outcome)
    client = types.SimpleNamespace(messages=messages)
    return claude.AnthropicAsker(client), messages  # ty: ignore[invalid-argument-type] # a fake client


def _request(**changes: Any) -> claude.Request[Verdict]:
    """A judge's request, with `changes`."""
    request = claude.Request(
        model=claude.SONNET,
        system=("You check runs.", "AGENT INSTRUCTIONS"),
        user="<run>...</run>",
        answer_type=Verdict,
        effort="high",
        max_tokens=16_000,
    )
    return request if not changes else claude.Request(**{**request.__dict__, **changes})


async def test_a_finished_answer_comes_back_with_its_usage_and_the_call_sends_no_thinking_setting() -> (
    None
):
    answer = Verdict(verdict="sound", reasons="The move follows [q1].")
    asker, messages = _asker(_response("end_turn", answer))

    reply = await asker.ask(_request())

    assert reply.answer == answer
    assert reply.usage == claude.Usage(
        input_tokens=1000, output_tokens=200, cache_read_tokens=3000, cache_write_tokens=0
    )
    (sent,) = messages.sent
    assert sent["model"] == "claude-sonnet-5-5"
    assert sent["max_tokens"] == 16_000
    assert sent["output_format"] is Verdict
    assert sent["output_config"] == {"effort": "high"}
    assert sent["messages"] == [{"role": "user", "content": "<run>...</run>"}]
    # Thinking stays the model's default: an explicit "disabled" is a 400 on Sonnet 5.5.
    assert "thinking" not in sent
    # Each system part is its own block; the last one is cached across runs.
    assert sent["system"] == [
        {"type": "text", "text": "You check runs."},
        {"type": "text", "text": "AGENT INSTRUCTIONS", "cache_control": {"type": "ephemeral"}},
    ]


@pytest.mark.parametrize(
    ("outcome", "raised"),
    [
        (_response("max_tokens"), claude.CutOff),
        (_response("end_turn", None), claude.CutOff),
        (pydantic.ValidationError.from_exception_data("Verdict", []), claude.CutOff),
        (_response("refusal"), claude.Refused),
        (
            anthropic.APIConnectionError(request=httpx2.Request("POST", "https://api.invalid")),
            claude.CallFailed,
        ),
    ],
    ids=["cut-off", "no-answer", "does-not-fit", "refusal", "network"],
)
async def test_each_failure_comes_back_as_its_own_kind(
    outcome: object, raised: type[Exception]
) -> None:
    asker, _ = _asker(outcome)

    with pytest.raises(raised):
        await asker.ask(_request())


class _Scripted:
    """An asker that gives the scripted outcomes in turn; an exception is raised."""

    def __init__(self, *outcomes: object) -> None:
        self.outcomes = list(outcomes)
        self.calls = 0

    async def ask[AnswerT: pydantic.BaseModel](
        self, request: claude.Request[AnswerT]
    ) -> claude.Reply[AnswerT]:
        """The next scripted outcome."""
        del request
        self.calls += 1
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return claude.Reply(outcome, claude.Usage(10, 5, 0, 0))  # ty: ignore[invalid-argument-type] # scripted


GOOD = Verdict(verdict="sound", reasons="Fine [q1].")


@pytest.mark.parametrize(
    "first",
    [claude.CutOff("max_tokens", claude.Usage(10, 5, 0, 0)), Verdict(verdict="sound", reasons="")],
    ids=["cut-off", "fails-the-check"],
)
async def test_a_cut_off_or_unchecked_answer_is_asked_once_more(first: object) -> None:
    asker = _Scripted(first, GOOD)

    replies = await claude.ask_twice(
        asker, _request(), check=lambda answer: None if answer.reasons else "no reasons"
    )

    assert asker.calls == 2
    assert replies.answer == GOOD
    # Both calls are paid for.
    assert replies.usage == claude.Usage(20, 10, 0, 0)


async def test_a_second_failure_ends_with_no_answer() -> None:
    asker = _Scripted(claude.CutOff("max_tokens"), claude.CutOff("max_tokens"))

    with pytest.raises(claude.CallFailed, match="cut off"):
        await claude.ask_twice(asker, _request())

    assert asker.calls == 2


async def test_a_refusal_is_not_asked_again() -> None:
    asker = _Scripted(claude.Refused("cyber"), GOOD)

    with pytest.raises(claude.CallFailed, match="refused"):
        await claude.ask_twice(asker, _request())

    assert asker.calls == 1


def test_cost_counts_cached_input_at_its_own_price() -> None:
    usage = claude.Usage(
        input_tokens=1_000_000,
        output_tokens=100_000,
        cache_read_tokens=1_000_000,
        cache_write_tokens=1_000_000,
    )

    # Sonnet 5.5: $2 in, $10 out, $0.10 a cached read, $2.50 a cache write, per million.
    assert claude.cost_usd(claude.SONNET, usage) == pytest.approx(2 + 1 + 0.10 + 2.50)
    # Haiku 5.5: $0.10 in, $0.50 out.
    assert claude.cost_usd(claude.HAIKU, claude.Usage(1_000_000, 1_000_000, 0, 0)) == (
        pytest.approx(0.60)
    )


def _rate_limited(headers: dict[str, str]) -> anthropic.RateLimitError:
    """The API's 429, with `headers`."""
    request = httpx2.Request("POST", "https://api.invalid")
    response = httpx2.Response(429, headers=headers, request=request)
    return anthropic.RateLimitError("rate limited", response=response, body=None)


@pytest.mark.parametrize(
    ("headers", "waited"),
    [
        ({"retry-after": "7"}, 7.0),
        ({}, 15.0),
        ({"retry-after": "0"}, 15.0),
        ({"retry-after": "soon"}, 15.0),
    ],
    ids=["retry-after", "no-header", "zero", "not-a-number"],
)
async def test_a_rate_limit_waits_as_long_as_the_api_says_then_asks_again(
    headers: dict[str, str], waited: float
) -> None:
    """A rate limit never costs a verdict: the asker waits, then asks again."""
    answer = Verdict(verdict="sound", reasons="It follows.")
    messages = _Messages(
        [_rate_limited(headers), _rate_limited(headers), _response("end_turn", answer)]
    )
    waits: list[float] = []

    async def wait(seconds: float) -> None:
        waits.append(seconds)

    client = types.SimpleNamespace(messages=messages)
    asker = claude.AnthropicAsker(client, wait=wait)  # ty: ignore[invalid-argument-type] # a fake client

    try:
        got = (await asker.ask(_request())).answer
    except claude.CallFailed as failed:
        got = failed

    assert (got, waits, len(messages.sent)) == (answer, [waited, waited], 3)
