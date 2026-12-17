"""Claude in the agent's place: the loop's conversation goes out, and its reply comes back, whole."""

import contextlib
import datetime
import types
import uuid
from collections.abc import AsyncGenerator
from typing import Any

import anthropic
import httpx2
import pytest

from tests.agent.review.fakes import ListedSearch, pages
from tests.agent.review.station.factories import station_facts
from velib.agent.review.loop import run_task
from velib.agent.review.model import ModelCallFailed
from velib.agent.review.station.task import StationTask
from velib.agent.review.tools import specs as tools
from velib.evals.experiments.claude_model import ClaudeChatModel

THINKING = {"type": "thinking", "thinking": "", "signature": "c2ln"}
KEEP = {"decision": "keep", "direction": None, "bikes_needed": None, "by_when": None}


def reply(stop_reason: str, *blocks: dict[str, Any]) -> anthropic.types.Message:
    """A reply of the Messages API: 100 fresh tokens, 1,000 written, 9,000 cached, 500 out."""
    return anthropic.types.Message.model_validate(
        {
            "id": "msg_1",
            "type": "message",
            "role": "assistant",
            "model": "claude-opus-5-5",
            "stop_reason": stop_reason,
            "stop_sequence": None,
            "content": list(blocks),
            "usage": {
                "input_tokens": 100,
                "cache_creation_input_tokens": 1000,
                "cache_read_input_tokens": 9000,
                "output_tokens": 500,
            },
        }
    )


def use(id: str, name: str, **arguments: Any) -> dict[str, Any]:
    return {"type": "tool_use", "id": id, "name": name, "input": arguments}


class _Messages:
    """The client's `messages`: records each call, streams the scripted replies in turn."""

    def __init__(self, *replies: object) -> None:
        self._replies = list(replies)
        self.sent: list[dict[str, Any]] = []

    @contextlib.asynccontextmanager
    async def stream(self, **sent: Any) -> AsyncGenerator[Any]:
        """Record the call, then give the next scripted reply, or raise it."""
        self.sent.append(sent)
        outcome = self._replies.pop(0)
        if isinstance(outcome, Exception):
            raise outcome

        async def get_final_message() -> object:
            return outcome

        yield types.SimpleNamespace(get_final_message=get_final_message)


def model_of(*replies: object) -> tuple[ClaudeChatModel, _Messages]:
    """The model on a client that gives `replies`."""
    messages = _Messages(*replies)
    client = types.SimpleNamespace(messages=messages)
    return ClaudeChatModel(client), messages  # ty: ignore[invalid-argument-type] # a fake client


async def test_a_whole_run_goes_through_with_claudes_own_blocks_sent_back_unchanged() -> None:
    """The real loop: two calls in one reply, a reply with no call, then the answer."""
    first = (
        THINKING,
        use("a", tools.WEB_SEARCH, query="Events", objective="Find events."),
        use("b", tools.WEB_SEARCH, query="Strikes", objective="Find strikes."),
    )
    answer = {
        "move": KEEP | {"reason": "Nearly full [context]."},
        "reports": [],
        "note_for_next_run": None,
    }
    model, messages = model_of(
        reply("tool_use", *first),
        reply("end_turn", {"type": "text", "text": "Done."}),
        reply("tool_use", use("c", "submit_decision", **answer)),
    )
    record = await run_task(
        StationTask(station_facts()),
        agent_run_id=uuid.uuid4(),
        model=model,
        queries=None,  # ty: ignore[invalid-argument-type] # no query in this run
        search=ListedSearch(pages("Nothing on"), pages("No strike")),
        clock=lambda: datetime.datetime(2026, 12, 1, tzinfo=datetime.UTC),
    )
    assert record.error is None
    assert (record.status, record.model) == ("ok", "claude-opus-5-5")
    last = messages.sent[-1]
    assert last["system"] == record.messages[0]["content"]
    assert [message["role"] for message in last["messages"]] == [
        "user", "assistant", "user", "assistant", "user",
    ]  # fmt: skip
    assert last["messages"][1]["content"] == list(first)
    assert [part["tool_use_id"] for part in last["messages"][2]["content"]] == ["a", "b"]
    assert "Nothing on" in last["messages"][2]["content"][0]["content"]
    assert last["messages"][4]["content"].startswith("Carry on")
    # Opus 5.5 refuses a forced call, and a schema's minimum under strict mode.
    assert "tool_choice" not in last
    assert not any("strict" in tool for tool in last["tools"])
    assert last["output_config"] == {"effort": "high"}
    # 3 calls of 100 fresh at $4, 1,000 written at $5, 9,000 cached at $0.20, 500 out at $20.
    per_call = (100 * 4 + 1000 * 5 + 9000 * 0.20 + 500 * 20) / 1_000_000
    searches = 2 * 0.007
    assert record.cost_usd == pytest.approx(3 * per_call + searches)
    assert record.input_tokens == 3 * 10_100


@pytest.mark.parametrize(
    "outcome",
    [
        reply("refusal"),
        reply("max_tokens", THINKING),
        anthropic.APIConnectionError(request=httpx2.Request("POST", "https://api.invalid")),
    ],
    ids=["refusal", "cut-off", "network"],
)
async def test_a_call_with_no_usable_reply_fails_the_run(outcome: object) -> None:
    model, _ = model_of(outcome)
    with pytest.raises(ModelCallFailed):
        await model.complete([{"role": "system", "content": "S"}], [], "key")


async def test_a_rate_limit_is_waited_out() -> None:
    request = httpx2.Request("POST", "https://api.invalid")
    limited = anthropic.RateLimitError(
        "slow down", response=httpx2.Response(429, request=request, headers={"retry-after": "7"}),
        body=None,
    )  # fmt: skip
    waits: list[float] = []

    async def wait(seconds: float) -> None:
        waits.append(seconds)

    messages = _Messages(limited, reply("end_turn", {"type": "text", "text": "Hi"}))
    model = ClaudeChatModel(types.SimpleNamespace(messages=messages), wait)  # ty: ignore[invalid-argument-type] # a fake client
    found = await model.complete([{"role": "system", "content": "S"}], [], "key")
    assert (waits, found.message["content"]) == ([7.0], "Hi")
