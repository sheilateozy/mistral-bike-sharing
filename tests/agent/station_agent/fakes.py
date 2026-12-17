"""Stand-ins for the model and the web: a scripted model, and searches from a list."""

import copy
import json
from collections.abc import Mapping, Sequence
from types import MappingProxyType
from typing import Any

from velib.agent.station_agent import llm
from velib.agent.station_agent.tools.web_search import SearchResponse, WebResult


def call(tool: str, call_id: str = "c1", **arguments: Any) -> dict[str, Any]:
    """One tool call, in the shape the API sends it."""
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": tool, "arguments": json.dumps(arguments)},
        "index": 0,
    }


def says(*tool_calls: dict[str, Any], thinking: str = "Let me look.") -> llm.ModelReply:
    """A model reply that thinks, then makes `tool_calls`; it reports 1,000/100/50 tokens."""
    return llm.ModelReply(
        message={
            "role": "assistant",
            "content": [
                {
                    "type": "thinking",
                    "thinking": [{"type": "text", "text": thinking}],
                    "signature": "c2ln",
                }
            ],
            "tool_calls": list(tool_calls),
        },
        input_tokens=1000,
        cached_input_tokens=100,
        output_tokens=50,
    )


class ScriptedModel:
    """A model that gives its scripted replies in order and keeps what it was sent.

    A scripted exception is raised instead of returned. When the script runs out,
    the last reply repeats, with a fresh call id each time.
    """

    name = "scripted-model"
    settings: Mapping[str, Any] = MappingProxyType({"model": "scripted-model"})

    def __init__(self, *replies: llm.ModelReply | Exception) -> None:
        self._replies = list(replies)
        self.seen: list[list[dict[str, Any]]] = []
        self.cache_keys: list[str] = []
        self.tools: list[Sequence[dict[str, Any]]] = []

    async def complete(
        self, messages: Sequence[dict[str, Any]], tools: Sequence[dict[str, Any]], cache_key: str
    ) -> llm.ModelReply:
        """Record the conversation so far and give the next scripted reply."""
        self.seen.append(copy.deepcopy(list(messages)))
        self.tools.append(tools)
        self.cache_keys.append(cache_key)
        repeating = len(self._replies) == 1
        reply = self._replies[0] if repeating else self._replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        if repeating:
            message = copy.deepcopy(reply.message)
            for tool_call in message.get("tool_calls", []):
                tool_call["id"] = f"repeat{len(self.seen)}"
            return reply.model_copy(update={"message": message})
        return reply


class ListedSearch:
    """A search back end that gives its scripted answers in order and keeps the questions."""

    def __init__(self, *answers: SearchResponse | Exception) -> None:
        self._answers = list(answers)
        self.asked: list[tuple[str, str]] = []

    async def search(self, query: str, objective: str) -> SearchResponse:
        """Record the question and give the next scripted answer."""
        self.asked.append((query, objective))
        answer = self._answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def pages(*titles: str, cost_usd: float = 0.007, notices: Sequence[dict] = ()) -> SearchResponse:
    """A search answer with one page per title; each page's highlight says "Départ à 14h"."""
    return SearchResponse(
        results=[
            WebResult(
                title=title,
                url=f"https://example.org/{number}",
                publishedDate="2026-11-27T09:00:00.000Z",
                highlights=["Départ à 14h de République."],
            )
            for number, title in enumerate(titles, start=1)
        ],
        notices=list(notices),
        cost_usd=cost_usd,
    )
