"""Claude in the agent's place, for experiments only: the agent itself runs on Mistral Large.

An experiment compares two setups of the agent on one model, so the model may be
another than the agent's, as long as both sides get the same one. `ClaudeChatModel` is a
`ChatModel`: the agent's loop, tools, checks and texts stay exactly as they are, and
only an experiment ever hands it to them. The job's command always builds
`MistralChatModel`.

Where Claude's API differs from Mistral's (Anthropic's docs, read 17 Dec 2026):

- Opus 5.5 refuses a forced tool call, so the tool choice is "auto". A reply with no
  call gets the loop's own nudge, as with Mistral.
- Its strict tools take no minimum, maximum or length, so the tools go without strict
  mode. The loop checks every argument itself and sends a problem back to the model.
- Its thinking must come back unchanged, so each reply's blocks are kept whole in the
  conversation, under `CONTENT`, and sent back as they came.
"""

import asyncio
import json
from collections.abc import Awaitable, Callable, Mapping, Sequence
from types import MappingProxyType
from typing import Any, Final

import anthropic

from velib.agent.station_agent.llm import ModelCallFailed, ModelReply
from velib.evals.judges.ask_claude import OPUS, Effort, Usage, cost_usd, patiently

EFFORT: Final[Effort] = "high"
# Room for the thinking and the answer of one reply.
MAX_TOKENS: Final = 32_000
# The hard limit on one reply, rate-limit waits and the SDK's own retries included.
CALL_SECONDS: Final = 900.0
# Where a saved reply keeps Claude's own blocks.
CONTENT: Final = "claude_content"


class ClaudeReply(ModelReply):
    """One reply of Claude; `input_tokens` counts every token read, cached ones too."""

    cache_write_tokens: int = 0

    @property
    def cost_usd(self) -> float:
        """What the call cost at Claude's prices."""
        fresh = self.input_tokens - self.cached_input_tokens - self.cache_write_tokens
        return cost_usd(
            OPUS,
            Usage(fresh, self.output_tokens, self.cached_input_tokens, self.cache_write_tokens),
        )


class ClaudeChatModel:
    """Claude Opus 5.5 at high effort, through the Messages API."""

    name = OPUS
    settings: Mapping[str, Any] = MappingProxyType(
        {"model": OPUS, "effort": EFFORT, "tool_choice": "auto", "max_tokens": MAX_TOKENS}
    )

    def __init__(
        self,
        client: anthropic.AsyncAnthropic,
        wait: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        """The caller closes `client`; `wait` is how a rate limit is sat out."""
        self._client = client
        self._wait = wait

    async def complete(
        self, messages: Sequence[dict[str, Any]], tools: Sequence[dict[str, Any]], cache_key: str
    ) -> ModelReply:
        """Claude's next message, in the shape the agent's loop reads.

        Raises `ModelCallFailed` on an API error, a timeout, a refusal, or a reply cut off.
        """
        del cache_key  # Claude finds the cached start of the conversation by itself
        system, *rest = messages

        async def ask() -> anthropic.types.Message:
            async with self._client.messages.stream(
                model=OPUS,
                max_tokens=MAX_TOKENS,
                system=system["content"],
                messages=to_claude(rest),
                tools=[to_claude_tool(tool) for tool in tools],
                output_config={"effort": EFFORT},
                cache_control={"type": "ephemeral"},
            ) as stream:
                return await stream.get_final_message()

        try:
            async with asyncio.timeout(CALL_SECONDS):
                reply = await patiently(ask, self._wait)
        except anthropic.APIStatusError as error:
            raise ModelCallFailed(f"Claude answered {error.status_code}.") from error
        except (anthropic.APIError, TimeoutError) as error:
            raise ModelCallFailed(
                f"Claude gave no usable answer ({type(error).__name__})."
            ) from error
        if reply.stop_reason in {"refusal", "max_tokens"}:
            raise ModelCallFailed(f"Claude's reply ended early ({reply.stop_reason}).")
        cached = reply.usage.cache_read_input_tokens or 0
        written = reply.usage.cache_creation_input_tokens or 0
        return ClaudeReply(
            message=_to_loop(reply),
            input_tokens=reply.usage.input_tokens + cached + written,
            cached_input_tokens=cached,
            cache_write_tokens=written,
            output_tokens=reply.usage.output_tokens,
        )


def to_claude_tool(tool: Mapping[str, Any]) -> Any:
    """One of the loop's tools as Claude takes it: the same name, words and arguments."""
    function = tool["function"]
    return {
        "name": function["name"],
        "description": function["description"],
        "input_schema": function["parameters"],
    }


def to_claude(messages: Sequence[Mapping[str, Any]]) -> list[Any]:
    """The loop's conversation after its system prompt, as Claude takes it.

    The results of one reply's tool calls go together in one user message.
    """
    sent: list[Any] = []
    for message in messages:
        if message["role"] == "assistant":
            sent.append({"role": "assistant", "content": message[CONTENT]})
        elif message["role"] == "user":
            sent.append({"role": "user", "content": message["content"]})
        else:
            result = {
                "type": "tool_result",
                "tool_use_id": message["tool_call_id"],
                "content": message["content"],
            }
            if sent[-1]["role"] == "user":
                sent[-1]["content"].append(result)
            else:
                sent.append({"role": "user", "content": [result]})
    return sent


def _to_loop(reply: anthropic.types.Message) -> dict[str, Any]:
    """Claude's reply as the loop reads one: its text, its tool calls, and its own blocks."""
    return {
        "role": "assistant",
        "content": "".join(block.text for block in reply.content if block.type == "text"),
        "tool_calls": [
            {
                "id": block.id,
                "type": "function",
                "function": {
                    "name": block.name,
                    "arguments": json.dumps(block.input, ensure_ascii=False),
                },
            }
            for block in reply.content
            if block.type == "tool_use"
        ],
        CONTENT: [block.model_dump(mode="json", exclude_unset=True) for block in reply.content],
    }
