"""Turning a saved run into what the page shows: cited reasons, and the run's steps in order."""

import json
import re
from collections.abc import Mapping, Sequence
from typing import Any, Final

from velib.agent.review.checks import CONTEXT, LABEL
from velib.agent.tables import ToolCall
from velib.web.schemas import Citation, CodeNote, ModelTurn, Passage, Step, ToolStep

_BRACKET: Final = re.compile(rf"\s*\[\s*({LABEL}(?:\s*,\s*{LABEL})*)\s*\]")


def result_ids(call: ToolCall) -> list[str]:
    """The labels a tool call's output carries: one for a query, one per page for a search."""
    if call.result_id:
        return [call.result_id]
    if isinstance(call.result, dict) and isinstance(call.result.get("results"), list):
        return [page["id"] for page in call.result["results"] if isinstance(page, dict)]
    return []


def label_index(calls: Sequence[ToolCall]) -> dict[str, int]:
    """Each label of a run, mapped to the place (`seq`) of the tool call that made it."""
    return {label: call.seq for call in calls for label in result_ids(call)}


def passages(text: str | None, labels: Mapping[str, int]) -> list[Passage]:
    """A reason cut into passages, each followed by the labels it cites.

    `[context]` citations are dropped: they point at the facts code gave the agent,
    which the reader can't open as a step. A bracket that held only `[context]`
    vanishes, and its text runs on into the next passage.
    """
    if not text:
        return []
    found: list[Passage] = []
    pending = ""
    position = 0
    for match in _BRACKET.finditer(text):
        pending += text[position : match.start()]
        position = match.end()
        cited = [
            Citation(label=label, seq=labels.get(label))
            for label in (part.strip() for part in match.group(1).split(","))
            if label != CONTEXT
        ]
        if cited:
            found.append(Passage(text=pending, citations=cited))
            pending = ""
    pending += text[position:]
    if pending:
        found.append(Passage(text=pending, citations=[]))
    return found


def _content_text(content: Any) -> tuple[str, str]:
    """An assistant message's thinking and its plain text, each joined into one string."""
    if isinstance(content, str):
        return "", content
    thinking, text = [], []
    for chunk in content or []:
        if chunk.get("type") == "thinking":
            thinking += [part.get("text", "") for part in chunk.get("thinking") or []]
        elif chunk.get("type") == "text":
            text.append(chunk.get("text", ""))
    return "\n\n".join(thinking), "".join(text)


def _arguments(raw: Any) -> dict[str, Any]:
    """A tool call's arguments as the model sent them: a JSON text or an object."""
    if isinstance(raw, dict):
        return raw
    try:
        parsed = json.loads(raw)
    except TypeError, json.JSONDecodeError:
        return {"unparsed": raw}
    return parsed if isinstance(parsed, dict) else {"unparsed": raw}


def steps(messages: Sequence[Mapping[str, Any]], calls: Sequence[ToolCall]) -> list[Step]:
    """The run after its first two messages (instructions, context), as turns and code notes.

    The loop saves one `tool_calls` row per tool call, in the order the model made
    them, so the n-th call in the messages is the row with `seq` n. A call with no
    row (which the loop never writes) still shows, from the message alone.
    """
    rows = {call.seq: call for call in calls}
    seen = {
        message.get("tool_call_id"): message.get("content")
        for message in messages
        if message.get("role") == "tool"
    }
    found: list[Step] = []
    seq = 0
    for message in messages[2:]:
        role = message.get("role")
        if role == "user":
            found.append(CodeNote(text=str(message.get("content", ""))))
        if role != "assistant":
            continue
        thinking, text = _content_text(message.get("content"))
        tools = []
        for call in message.get("tool_calls") or []:
            seq += 1
            row = rows.get(seq)
            output = seen.get(call.get("id"))
            if row is None:
                tools.append(
                    ToolStep(
                        seq=seq,
                        tool=call["function"]["name"],
                        arguments=_arguments(call["function"].get("arguments")),
                        objective=None,
                        ok=True,
                        error=None,
                        row_count=None,
                        duration_ms=None,
                        result_ids=[],
                        result=None,
                        seen=output,
                    )
                )
                continue
            tools.append(
                ToolStep(
                    seq=seq,
                    tool=row.tool,
                    arguments=row.arguments,
                    objective=row.objective,
                    ok=row.ok,
                    error=row.error,
                    row_count=row.row_count,
                    duration_ms=row.duration_ms,
                    result_ids=result_ids(row),
                    result=row.result,
                    seen=output,
                )
            )
        number = sum(1 for step in found if isinstance(step, ModelTurn)) + 1
        found.append(ModelTurn(number=number, thinking=thinking, text=text, tools=tools))
    return found
