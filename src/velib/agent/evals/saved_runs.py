"""A finished agent run as the judges read it: what it saw, and the answer it gave.

The judges read only what the run saved: its messages, in order (the system prompt
first, then the brief, which is the [context]), and its answer. `label_contents` gives
each citation label the content the agent saw under it: for [q1], that query's
arguments and its result; for [w1], the arguments of the search that found it and that
one page, not the search's other pages; for [context], the brief. A call that failed
gets no label, as in the run itself.
"""

import dataclasses
import datetime
import json
import uuid
from collections.abc import Sequence
from typing import Any

from velib.agent.review.checks import CONTEXT


@dataclasses.dataclass(frozen=True)
class SavedRun:
    """One run that ended with the agent's own answer.

    `answer` has the submitted answer's fields: `move` (with its `reason`), `reports`
    (each with its `reason`) and `note_for_next_run`.
    """

    agent_run_id: uuid.UUID
    run_kind: str
    label: str | None
    clock: datetime.datetime | None
    prompt_version: str
    messages: Sequence[dict[str, Any]]
    answer: dict[str, Any]
    # The station as the judges are told it: see `station_place`.
    station_place: str
    # The look-up tools' definitions the run was given, as it saved them; None on a run that saved none.
    tools: Sequence[dict[str, Any]] | None = None

    def reasons(self) -> list[str]:
        """The move's reason, then each report's reason; never the note for the next run."""
        return [self.answer["move"]["reason"], *(r["reason"] for r in self.answer["reports"])]


def station_place(name: str, code: str, latitude: float, longitude: float) -> str:
    """The station's name, its Paris district and its coordinates, for the judges.

    Such as "Haies - Réunion, in the 20e arrondissement of Paris, at 48.8539, 2.4024".
    The district is the station code without its last three digits; it is left out
    when that isn't 1 to 20.
    """
    head = code[:-3]
    district = int(head) if head.isdigit() and not head.startswith("0") else None
    parts = [name]
    if district is not None and 1 <= district <= 20:
        ordinal = "1er" if district == 1 else f"{district}e"
        parts.append(f"in the {ordinal} arrondissement of Paris")
    parts.append(f"at {latitude:.4f}, {longitude:.4f}")
    return ", ".join(parts)


def label_contents(messages: Sequence[dict[str, Any]]) -> dict[str, str]:
    """Each label of the run, with the content the agent saw under it, as text."""
    contents = {CONTEXT: messages[1]["content"]}
    calls: dict[str, tuple[str, Any]] = {}
    for message in messages:
        for call in message.get("tool_calls") or ():
            function = call["function"]
            calls[call["id"]] = (function["name"], _parsed(function["arguments"]))
        if message["role"] != "tool" or message.get("tool_call_id") not in calls:
            continue
        name, arguments = calls[message["tool_call_id"]]
        result = _parsed(message["content"])
        if not isinstance(result, dict):
            continue
        if isinstance(result.get("id"), str):
            contents[result["id"]] = _shown(name, arguments, message["content"])
        for page in result.get("results") or ():
            contents[page["id"]] = _shown(name, arguments, json.dumps(page, ensure_ascii=False))
    return contents


def _parsed(text: Any) -> Any:
    """`text` read as JSON when it is a JSON string; otherwise `text` itself."""
    if not isinstance(text, str):
        return text
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return text


def _shown(tool: str, arguments: Any, result: str) -> str:
    """One label's content: the call the agent made and what came back."""
    called = json.dumps(arguments, ensure_ascii=False)
    return f"Tool: {tool}\nArguments: {called}\nResult: {result}"
