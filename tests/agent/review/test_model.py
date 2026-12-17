"""The Mistral adapter, against a stand-in for Mistral's HTTP API."""

import asyncio
import json
from typing import Any

import httpx2
import mistralai.client.utils
import pydantic
import pytest

from tests.agent.review.draft_task import DRAFT_LOOKUP_TOOLS as TOOL_SPECS
from velib.agent.review import model

# An assistant message in the shape the API sends when the model reasons and calls a tool
# (https://docs.mistral.ai/inference/conversations/reasoning).
API_MESSAGE = {
    "role": "assistant",
    "content": [
        {
            "type": "thinking",
            "thinking": [{"type": "text", "text": "I should count the rows first."}],
            "signature": "c2lnbmF0dXJl",
        },
        {"type": "text", "text": "Let me check."},
    ],
    "tool_calls": [
        {
            "id": "D681PevKs",
            "type": "function",
            "function": {"name": "query_data", "arguments": '{"query": "select 1 limit 1"}'},
            "index": 0,
        }
    ],
}
# Retries that don't make a test wait: at most three tries a few milliseconds apart.
# Pauses of 1 ms between tries. The budget is a whole minute, so a busy machine
# never runs out of it before the second try: these tests end when the stand-in
# server answers, not when a timer fires.
QUICK_RETRIES = mistralai.client.utils.RetryConfig(
    "backoff",
    mistralai.client.utils.BackoffStrategy(1, 2, 1.0, max_elapsed_time=60_000, jitter_ms=0),
    retry_connection_errors=True,
)
# For trouble that never passes: give up 40 ms after the first try began.
SOON_GIVES_UP = mistralai.client.utils.RetryConfig(
    "backoff",
    mistralai.client.utils.BackoffStrategy(1, 2, 1.0, max_elapsed_time=40, jitter_ms=0),
    retry_connection_errors=True,
)
CONVERSATION = [
    {"role": "system", "content": "You review one station."},
    {"role": "user", "content": "Station 7 has 25 docks."},
]


def completion(message: dict | None = API_MESSAGE, cached: int = 64) -> httpx2.Response:
    """The API's 200 answer carrying `message`, or carrying no choice at all."""
    choices: list[dict[str, Any]] = (
        [] if message is None else [{"index": 0, "finish_reason": "tool_calls"}]
    )
    if message is not None:
        choices[0]["message"] = message
    return httpx2.Response(
        200,
        json={
            "id": "cmpl-1",
            "object": "chat.completion",
            "created": 1797066000,
            "model": "mistral-large-4-0",
            "choices": choices,
            "usage": {
                "prompt_tokens": 1000,
                "completion_tokens": 200,
                "total_tokens": 1200,
                "prompt_tokens_details": {"cached_tokens": cached},
            },
        },
    )


class Mistral:
    """A stand-in for Mistral's server: records each request and replays scripted answers."""

    def __init__(self, *answers: httpx2.Response | Exception) -> None:
        self.answers = list(answers)
        self.requests: list[httpx2.Request] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        """Record `request` and give the next scripted answer."""
        self.requests.append(request)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    def body(self, index: int) -> dict:
        """The JSON body of request number `index`."""
        return json.loads(self.requests[index].content)


def chat_model(
    server: Mistral, retries: mistralai.client.utils.RetryConfig = QUICK_RETRIES
) -> model.MistralChatModel:
    """The adapter, wired to the stand-in server with quick retries."""
    http = httpx2.AsyncClient(transport=httpx2.MockTransport(server))
    client = model.make_mistral_client(pydantic.SecretStr("mistral-test-key"), http, retries)
    return model.MistralChatModel(client)


async def test_the_request_pins_the_model_forces_a_tool_and_asks_for_reasoning() -> None:
    server = Mistral(completion())
    await chat_model(server).complete(CONVERSATION, TOOL_SPECS, cache_key="run-1")
    (request,) = server.requests
    assert request.url.path == "/v1/chat/completions"
    assert request.headers["authorization"] == "Bearer mistral-test-key"
    body = server.body(0)
    assert body["model"] == "mistral-large-4-0"
    assert body["tool_choice"] == "any"
    assert body["reasoning_effort"] == "high"
    assert body["prompt_cache_key"] == "run-1"
    assert body["messages"] == CONVERSATION
    assert body["tools"] == list(TOOL_SPECS)
    assert body["stream"] is False
    # What each run saves as its configuration is what the request sent.
    assert dict(chat_model(server).settings) == {
        key: body[key] for key in ("model", "reasoning_effort", "tool_choice")
    }


async def test_the_reply_is_the_apis_message_with_its_token_counts_and_cost() -> None:
    reply = await chat_model(Mistral(completion())).complete(CONVERSATION, TOOL_SPECS, "run-1")
    assert reply.message == API_MESSAGE
    assert (reply.input_tokens, reply.cached_input_tokens, reply.output_tokens) == (1000, 64, 200)
    # 936 fresh input tokens at $0.70, 64 cached at $0.07 and 200 output at $2.10, per million.
    assert reply.cost_usd == pytest.approx((936 * 0.70 + 64 * 0.07 + 200 * 2.10) / 1_000_000)


async def test_a_reply_goes_back_to_the_api_unchanged_thinking_and_signature_included() -> None:
    server = Mistral(completion(), completion())
    chat = chat_model(server)
    reply = await chat.complete(CONVERSATION, TOOL_SPECS, "run-1")
    tool_result = {
        "role": "tool",
        "name": "query_data",
        "tool_call_id": "D681PevKs",
        "content": '{"id": "q1", "rows": [[1]]}',
    }
    await chat.complete([*CONVERSATION, reply.message, tool_result], TOOL_SPECS, "run-1")
    # The SDK adds its own `prefix: false`; every field the API sent goes back as it came.
    assert server.body(1)["messages"] == [
        *CONVERSATION,
        {**API_MESSAGE, "prefix": False},
        tool_result,
    ]


async def test_usage_without_cache_details_counts_no_cached_tokens() -> None:
    answer = completion()
    body = json.loads(answer.content)
    del body["usage"]["prompt_tokens_details"]
    reply = await chat_model(Mistral(httpx2.Response(200, json=body))).complete(
        CONVERSATION, TOOL_SPECS, "run-1"
    )
    assert reply.cached_input_tokens == 0


@pytest.mark.parametrize(
    "trouble",
    [
        httpx2.Response(429, json={"message": "rate limit"}),
        httpx2.Response(503, json={"message": "busy"}),
        httpx2.ConnectError("no route"),
        httpx2.ReadTimeout("too slow"),
    ],
)
async def test_passing_trouble_is_tried_again(trouble: httpx2.Response | Exception) -> None:
    server = Mistral(trouble, completion())
    reply = await chat_model(server).complete(CONVERSATION, TOOL_SPECS, "run-1")
    assert reply.message == API_MESSAGE
    assert len(server.requests) == 2


async def test_a_server_error_that_stays_fails_with_its_status() -> None:
    server = Mistral(*[httpx2.Response(500, json={"message": "boom"})] * 200)
    with pytest.raises(model.ModelCallFailed, match="500") as failure:
        await chat_model(server, SOON_GIVES_UP).complete(CONVERSATION, TOOL_SPECS, "run-1")
    # That it tries again is proved above; how often it tried here depends on the machine.
    assert "mistral-test-key" not in str(failure.value)


async def test_a_network_failure_that_stays_fails_cleanly() -> None:
    server = Mistral(*[httpx2.ConnectError("no route")] * 200)
    with pytest.raises(model.ModelCallFailed, match="ConnectError"):
        await chat_model(server, SOON_GIVES_UP).complete(CONVERSATION, TOOL_SPECS, "run-1")


async def test_a_refused_request_is_not_tried_again() -> None:
    too_long = {"object": "error", "message": "Prompt contains too many tokens", "type": "invalid"}
    server = Mistral(httpx2.Response(400, json=too_long))
    with pytest.raises(model.ModelCallFailed, match=r"400.*too many tokens"):
        await chat_model(server).complete(CONVERSATION, TOOL_SPECS, "run-1")
    assert len(server.requests) == 1


@pytest.mark.parametrize(
    "answer",
    [completion(message=None), httpx2.Response(200, content=b"<html>not json</html>")],
)
async def test_an_answer_with_no_message_fails_cleanly(answer: httpx2.Response) -> None:
    with pytest.raises(model.ModelCallFailed):
        await chat_model(Mistral(answer)).complete(CONVERSATION, TOOL_SPECS, "run-1")


async def test_a_call_that_hangs_is_cut_at_the_hard_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    async def hang(_request: httpx2.Request) -> httpx2.Response:
        await asyncio.Event().wait()
        raise AssertionError("never reached")

    monkeypatch.setattr(model, "CALL_SECONDS", 0.05)
    http = httpx2.AsyncClient(transport=httpx2.MockTransport(hang))
    client = model.make_mistral_client(pydantic.SecretStr("mistral-test-key"), http, QUICK_RETRIES)
    with pytest.raises(model.ModelCallFailed, match="TimeoutError"):
        await model.MistralChatModel(client).complete(CONVERSATION, TOOL_SPECS, "run-1")
