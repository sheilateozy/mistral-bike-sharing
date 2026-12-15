"""Turning a saved run into what the page shows: cited reasons, and the run's steps in order."""

import json
import re
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Final

from velib.agent.review.checks import CONTEXT, LABEL
from velib.agent.review.station.task import SUBMIT_DECISION
from velib.agent.tables import Decision, Direction, ToolCall
from velib.web import kinds
from velib.web.schemas import (
    Citation,
    CodeNote,
    GivenNote,
    ModelTurn,
    Move,
    Passage,
    Report,
    Step,
    SubmittedAnswer,
    ToolStep,
)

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


# How the agent's brief hands a run the note its station's previous run left. The note
# may run over several lines: it ends where the brief's next "## " section starts.
_GIVEN_NOTE: Final = re.compile(
    r"^Your note from (?P<written>[^\n]*?\d{1,2}:\d{2}): (?P<text>.+?)(?=\n+## |\Z)",
    re.MULTILINE | re.DOTALL,
)


def given_note(context: str) -> GivenNote | None:
    """The note the run was given, lifted from its context as the brief writes it."""
    match = _GIVEN_NOTE.search(context)
    if match is None:
        return None
    return GivenNote(written=match["written"].strip(), text=match["text"].strip())


def _one_of[T](kind: Callable[[str], T], value: Any) -> T | None:
    """`value` as `kind`, or None when the agent sent something else."""
    try:
        return kind(value) if isinstance(value, str) else None
    except ValueError:
        return None


def answer(arguments: Mapping[str, Any], labels: Mapping[str, int]) -> SubmittedAnswer:
    """An answer as the agent sent it, read like a saved decision.

    A keep is sent with an empty move, as its tool asks: its move is code's proposal,
    which the page shows, so the answer holds none.
    """
    move = arguments.get("move")
    move = move if isinstance(move, Mapping) else {}
    decision = _one_of(Decision, move.get("decision"))
    direction = _one_of(Direction, move.get("direction"))
    bikes = move.get("bikes_needed")
    by_when = move.get("by_when")
    reports = arguments.get("reports")
    return SubmittedAnswer(
        decision=decision,
        move=None
        if decision == Decision.KEEP
        else Move(
            direction=direction,
            # The tool's schema asks for an integer; a bool is an int in Python, so refuse it.
            bikes_needed=bikes if isinstance(bikes, int) and not isinstance(bikes, bool) else 0,
            by_when=by_when if isinstance(by_when, str) else None,
        ),
        reason=passages(_text(move.get("reason")), labels),
        reports=[
            report(item, labels)
            for item in (reports if isinstance(reports, list) else [])
            if isinstance(item, Mapping)
        ],
        note_for_next_run=passages(_text(arguments.get("note_for_next_run")), labels),
    )


def report(sent: Mapping[str, Any], labels: Mapping[str, int]) -> Report:
    """One report as the agent sent or saved it, with its kind's heading for the card."""
    kind = kinds.kind_of(str(sent.get("kind", "")))
    count = sent.get("faulty_bikes_count")
    # The schema asks for an integer or nothing; anything else (a bool too) reads as no count.
    count = count if isinstance(count, int) and not isinstance(count, bool) else None
    return Report(
        kind=kind,
        faulty_bikes_count=count,
        heading=kinds.heading(kind, count),
        to_do=kinds.to_do(kind, count),
        reason=passages(_text(sent.get("reason")), labels),
    )


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def steps(messages: Sequence[Mapping[str, Any]], calls: Sequence[ToolCall]) -> list[Step]:
    """The run after its first two messages (instructions, context), as turns and code notes.

    The loop saves one `tool_calls` row per tool call, in the order the model made
    them, so the n-th call in the messages is the row with `seq` n. A call with no
    row (which the loop never writes) still shows, from the message alone.
    """
    rows = {call.seq: call for call in calls}
    labels = label_index(calls)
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
        for tool in tools:
            if tool.tool == SUBMIT_DECISION:
                tool.answer = answer(tool.arguments, labels)
        number = sum(1 for step in found if isinstance(step, ModelTurn)) + 1
        found.append(ModelTurn(number=number, thinking=thinking, text=text, tools=tools))
    return found
