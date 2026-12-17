"""The judges' one way to call Claude, and what counts as a failed call.

Every eval that asks Claude (grounded, sound) sends a `Request` through an `Asker`: one
streamed call on the async client, structured output to a Pydantic model, thinking left at
the model's default (on) with no limit of ours, and the effort set in `output_config`. The
SDK itself retries network and server errors (two more tries). After that, a call ends
one of four ways:

- an answer that fits the model;
- cut off (`stop_reason` "max_tokens", or an answer that doesn't fit the model): asked
  once more by `ask_twice`;
- refused (`stop_reason` "refusal"): not asked again;
- an API error that the SDK's retries didn't fix.

The last three end as `CallFailed`: no row is written, and the run counts as not judged,
never as failing. No other model steps in: the Anthropic SDK's guidance is to add a
server-side fallback model for Sonnet 5.5, and it is left out on purpose,
because another model's verdicts wouldn't be comparable.

Nothing here logs a prompt, an answer or the key.
"""

import asyncio
import dataclasses
import functools
from collections.abc import Awaitable, Callable
from typing import Any, Final, Literal, Protocol

import anthropic
import pydantic

from velib.evals.judges.config import get_judge_settings

type Effort = Literal["low", "medium", "high", "xhigh", "max"]

HAIKU: Final = "claude-haiku-5-5"
SONNET: Final = "claude-sonnet-5-5"
OPUS: Final = "claude-opus-5-5"  # no judge uses it: the experiments do

# The API wants a limit in every call, so it gets the most these models can write (the
# Models API says 128,000 for all three): nothing of ours ever cuts their thinking short.
MOST_TOKENS: Final = 128_000
# How long a stream may go silent before the try is given up.
TIMEOUT_SECONDS: Final = 300.0
# How long to wait after a rate limit when the API names no time.
RATE_LIMIT_SECONDS: Final = 15.0
# US dollars per million tokens: input, output, cached read, cache write (5-minute
# cache, 1.25 times input). From Anthropic's price list on 16 Dec 2026; used for the
# logs and the cost estimates only.
_PRICES: Final = {
    HAIKU: (0.10, 0.50, 0.01, 0.125),
    SONNET: (2.00, 10.00, 0.10, 2.50),
    OPUS: (4.00, 20.00, 0.20, 5.00),
}


@dataclasses.dataclass(frozen=True)
class Usage:
    """The tokens one or more calls used, as the API reported them."""

    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int

    def __add__(self, other: Usage) -> Usage:
        return Usage(
            *(
                getattr(self, field.name) + getattr(other, field.name)
                for field in dataclasses.fields(self)
            )
        )


NO_USAGE: Final = Usage(0, 0, 0, 0)


class CallFailed(Exception):
    """No usable answer came back; the message says which way, never what was sent."""


class CutOff(Exception):
    """The answer was cut off, or didn't fit its model: worth one more try.

    `usage` is what the call used, when the reply said; a cut-off call is paid for too.
    """

    def __init__(self, why: str, usage: Usage | None = None) -> None:
        super().__init__(why)
        self.usage = usage or NO_USAGE


class Refused(Exception):
    """The model declined to answer; the message is its `stop_details` category."""


@dataclasses.dataclass(frozen=True)
class Request[AnswerT: pydantic.BaseModel]:
    """One call: the system prompt's parts in order (the last one cached), the user message."""

    model: str
    system: tuple[str, ...]
    user: str
    answer_type: type[AnswerT]
    effort: Effort


@dataclasses.dataclass(frozen=True)
class Reply[AnswerT: pydantic.BaseModel]:
    """An answer that fits `answer_type`, and the tokens it took (every try included)."""

    answer: AnswerT
    usage: Usage


class Asker(Protocol):
    """Makes one call; raises `CutOff`, `Refused` or `CallFailed` when no answer comes back."""

    async def ask[AnswerT: pydantic.BaseModel](self, request: Request[AnswerT]) -> Reply[AnswerT]:
        """The answer to `request`, with the tokens it took."""
        ...


class AnthropicAsker:
    """The real `Asker`, on an `anthropic.AsyncAnthropic` client."""

    def __init__(
        self,
        client: anthropic.AsyncAnthropic,
        wait: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._client = client
        self._wait = wait

    async def ask[AnswerT: pydantic.BaseModel](self, request: Request[AnswerT]) -> Reply[AnswerT]:
        """One streamed call, as the API asks for at this length; `stop_reason` comes first.

        A rate limit is no failure: the call waits as long as the API's `retry-after`
        says (`RATE_LIMIT_SECONDS` when it names no time) and is made again, until the
        caller's own time limit stops it.
        """
        *plain, cached = request.system
        system: list[Any] = [{"type": "text", "text": part} for part in plain]
        system.append({"type": "text", "text": cached, "cache_control": {"type": "ephemeral"}})

        async def once() -> anthropic.types.ParsedMessage[AnswerT]:
            async with self._client.messages.stream(
                model=request.model,
                max_tokens=MOST_TOKENS,
                system=system,
                messages=[{"role": "user", "content": request.user}],
                output_format=request.answer_type,
                output_config={"effort": request.effort},
            ) as stream:
                return await stream.get_final_message()

        try:
            response = await patiently(once, self._wait)
        except pydantic.ValidationError as error:
            raise CutOff("the answer doesn't fit its model") from error
        except anthropic.APIError as error:
            # Its type only: the error's text can quote the request.
            raise CallFailed(f"the API failed: {type(error).__name__}") from error
        if response.stop_reason == "refusal":
            details = getattr(response, "stop_details", None)
            raise Refused(str(getattr(details, "category", "no category")))
        used = usage_of(response)
        if response.stop_reason == "max_tokens":
            raise CutOff("max_tokens", used)
        if response.parsed_output is None:
            raise CutOff("no answer in the reply", used)
        return Reply(response.parsed_output, used)


@functools.cache
def make_asker() -> AnthropicAsker:
    """The real asker, with the key from the judge's settings; the client is made once.

    Each try may be silent for `TIMEOUT_SECONDS`, and the SDK tries twice more after a network
    or server error (its default, named here). A judge started in the agent job is also
    stopped with the hour's runs, whatever is left of this.
    """
    key = get_judge_settings().anthropic_api_key.get_secret_value()
    client = anthropic.AsyncAnthropic(api_key=key, timeout=TIMEOUT_SECONDS, max_retries=2)
    return AnthropicAsker(client)


def usage_of(response: Any) -> Usage:
    """The tokens one response reports it used."""
    usage = response.usage
    return Usage(
        usage.input_tokens,
        usage.output_tokens,
        usage.cache_read_input_tokens or 0,
        usage.cache_creation_input_tokens or 0,
    )


async def patiently[T](
    call: Callable[[], Awaitable[T]], wait: Callable[[float], Awaitable[None]] = asyncio.sleep
) -> T:
    """`call`'s answer; after a rate limit, wait as long as the API asks and call again.

    Only the caller's own time limit stops it: a rate limit never costs an answer.
    """
    while True:
        try:
            return await call()
        except anthropic.RateLimitError as limited:
            await wait(_retry_after(limited))


def _retry_after(limited: anthropic.RateLimitError) -> float:
    """The seconds the API asks to wait, or `RATE_LIMIT_SECONDS` when it names none."""
    try:
        seconds = float(limited.response.headers.get("retry-after", ""))
    except ValueError:
        return RATE_LIMIT_SECONDS
    return seconds if seconds > 0 else RATE_LIMIT_SECONDS


async def ask_twice[AnswerT: pydantic.BaseModel](
    asker: Asker,
    request: Request[AnswerT],
    check: Callable[[AnswerT], str | None] = lambda _answer: None,
) -> Reply[AnswerT]:
    """Ask, and ask once more if the answer is cut off or `check` finds a problem in it.

    `check` gives one sentence naming a problem, or None; the second try is told it. Raises `CallFailed` when the
    second try fails too, at once on a refusal, and on an API error.
    """
    spent = NO_USAGE
    why = ""
    for _ in range(2):
        try:
            reply = await asker.ask(request)
        except CutOff as cut:
            spent += cut.usage
            why = f"cut off: {cut}"
            continue
        except Refused as refusal:
            raise CallFailed(f"refused: {refusal}") from refusal
        spent += reply.usage
        problem = check(reply.answer)
        if problem is None:
            return Reply(reply.answer, spent)
        why = f"failed the check: {problem}"
        request = dataclasses.replace(
            request,
            user=f"{request.user}\n\nAn earlier answer was refused: {problem}. Answer again, in full.",
        )
    raise CallFailed(why)


def cost_usd(model: str, usage: Usage) -> float:
    """What `usage` cost on `model`, in US dollars."""
    paid, made, read, written = _PRICES[model]
    return (
        usage.input_tokens * paid
        + usage.output_tokens * made
        + usage.cache_read_tokens * read
        + usage.cache_write_tokens * written
    ) / 1_000_000
