"""The model that reviews: the interface the loop talks to, and Mistral behind it."""

import asyncio
from collections.abc import Mapping, Sequence
from types import MappingProxyType
from typing import Any, Final, Protocol

import httpx2
import mistralai.client
import mistralai.client.errors
import mistralai.client.models
import mistralai.client.utils
import pydantic

# Mistral Large 4, pinned to one version, not the moving `mistral-large` alias
# (https://docs.mistral.ai/models/mistral-large-4-0, read 14 Dec 2026).
MODEL: Final = "mistral-large-4-0"
# Large 4 always reasons. Mistral recommends setting "high" explicitly
# (https://docs.mistral.ai/inference/conversations/reasoning, read 14 Dec 2026).
REASONING_EFFORT: Final = "high"
# "any" makes every reply a tool call, so a run can only end through its final tool.
TOOL_CHOICE: Final = "any"
# Dollars per million tokens (https://docs.mistral.ai/inference/pricing, read 14 Dec 2026).
INPUT_USD_PER_MILLION: Final = 0.70
CACHED_INPUT_USD_PER_MILLION: Final = 0.07
OUTPUT_USD_PER_MILLION: Final = 2.10

# One try at a model call may take five minutes, the time Mistral's own
# multi-turn reasoning example allows.
TRY_MILLISECONDS: Final = 300_000
# A failed try is tried again, with growing pauses, while under two minutes have
# passed since the first try began.
RETRIES: Final = mistralai.client.utils.RetryConfig(
    "backoff",
    mistralai.client.utils.BackoffStrategy(
        initial_interval=1_000, max_interval=30_000, exponent=2.0, max_elapsed_time=120_000
    ),
    retry_connection_errors=True,
)
# The hard limit on one call with its retries: a last try that starts just inside
# the two minutes, plus a pause, plus that try's five minutes.
CALL_SECONDS: Final = 480.0
# How much of an error answer's body is kept in the run's record.
ERROR_BODY_CHARS: Final = 500


class ModelCallFailed(Exception):
    """A model call that gave no reply, after its retries; `str()` is safe to store."""


class ModelReply(pydantic.BaseModel):
    """One reply of the model, and the tokens the call used.

    `message` is the assistant message as the API sent it: thinking chunks, text
    and tool calls. It goes back into the conversation unchanged.
    """

    model_config = pydantic.ConfigDict(frozen=True)

    message: dict[str, Any]
    input_tokens: int
    cached_input_tokens: int
    output_tokens: int

    @property
    def cost_usd(self) -> float:
        """What the call cost; cached input tokens are billed at the lower cached price."""
        fresh = self.input_tokens - self.cached_input_tokens
        return (
            fresh * INPUT_USD_PER_MILLION
            + self.cached_input_tokens * CACHED_INPUT_USD_PER_MILLION
            + self.output_tokens * OUTPUT_USD_PER_MILLION
        ) / 1_000_000


class ChatModel(Protocol):
    """Anything that can take a conversation and reply; tests use a scripted one.

    `settings` is what every call sends besides the conversation and the tools,
    saved with each run so its configuration can be read back.
    """

    name: str

    @property
    def settings(self) -> Mapping[str, Any]:
        """What every call sends besides the conversation and the tools."""
        ...

    async def complete(
        self, messages: Sequence[dict[str, Any]], tools: Sequence[dict[str, Any]], cache_key: str
    ) -> ModelReply:
        """The model's next message; raises `ModelCallFailed` if it gives none.

        `cache_key` is the same for every call of one conversation, so the provider
        can reuse the part of the prompt it has already read.
        """
        ...


def make_mistral_client(
    api_key: pydantic.SecretStr,
    async_client: httpx2.AsyncClient | None = None,
    retries: mistralai.client.utils.RetryConfig = RETRIES,
) -> mistralai.client.Mistral:
    """Mistral's client with our time limit and retries; tests pass a fake HTTP client."""
    return mistralai.client.Mistral(
        api_key=api_key.get_secret_value(),
        async_client=async_client,
        retry_config=retries,
        timeout_ms=TRY_MILLISECONDS,
    )


class MistralChatModel:
    """Mistral Large 4 through the chat completions API."""

    name = MODEL
    settings: Mapping[str, Any] = MappingProxyType(
        {"model": MODEL, "reasoning_effort": REASONING_EFFORT, "tool_choice": TOOL_CHOICE}
    )

    def __init__(self, client: mistralai.client.Mistral) -> None:
        """`client` comes from `make_mistral_client`; the caller closes it."""
        self._client = client

    async def complete(
        self, messages: Sequence[dict[str, Any]], tools: Sequence[dict[str, Any]], cache_key: str
    ) -> ModelReply:
        """One chat completion that must call a tool.

        Raises `ModelCallFailed` on an error status, a network failure or a timeout
        that outlasts the retries, and on an answer with no message in it.
        """
        try:
            async with asyncio.timeout(CALL_SECONDS):
                response = await self._client.chat.complete_async(
                    model=MODEL,
                    messages=list(messages),
                    tools=list(tools),
                    tool_choice=TOOL_CHOICE,
                    reasoning_effort=REASONING_EFFORT,
                    prompt_cache_key=cache_key,
                )
        except mistralai.client.errors.MistralError as error:
            raise ModelCallFailed(
                f"Mistral answered {error.status_code}: {error.body[:ERROR_BODY_CHARS]}"
            ) from error
        except (
            mistralai.client.errors.NoResponseError,
            httpx2.HTTPError,
            pydantic.ValidationError,
            TimeoutError,
        ) as error:
            raise ModelCallFailed(
                f"Mistral gave no usable answer ({type(error).__name__})."
            ) from error
        if not response.choices:
            raise ModelCallFailed("Mistral's answer held no message.")
        details = response.usage.prompt_tokens_details
        return ModelReply(
            # The same fields the API sent, so the thinking chunks go back as they came.
            message=response.choices[0].message.model_dump(
                mode="json", by_alias=True, exclude_unset=True
            ),
            input_tokens=response.usage.prompt_tokens or 0,
            cached_input_tokens=(
                details.cached_tokens or 0
                if isinstance(details, mistralai.client.models.PromptTokensDetails)
                else 0
            ),
            output_tokens=response.usage.completion_tokens or 0,
        )
