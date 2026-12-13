"""Saves a finished run: one `agent_runs` row and one `tool_calls` row per tool call."""

import decimal
import uuid
from typing import Any

import sqlalchemy.ext.asyncio

from velib.agent import tables
from velib.agent.review.loop import RunRecord

# Postgres can't store this character in text or JSON; a web page or the model can send it.
_NUL = "\x00"


def storable(value: Any) -> Any:
    """`value` with the NUL character taken out of every string, however deep it sits."""
    match value:
        case str():
            return value.replace(_NUL, "")
        case list() | tuple():
            return [storable(item) for item in value]
        case dict():
            return {storable(key): storable(item) for key, item in value.items()}
        case _:
            return value


def add_run(
    session: sqlalchemy.ext.asyncio.AsyncSession,
    record: RunRecord,
    *,
    plan_run_id: uuid.UUID | None,
    station_id: int,
    run_kind: str,
    label: str | None,
) -> None:
    """Add `record` to `session`: the run with its whole conversation, and its tool calls.

    The caller commits, so the run is saved together with whatever the run decided.
    """
    answer = record.answer or {}
    session.add(
        tables.AgentRun(
            agent_run_id=record.agent_run_id,
            task=record.task,
            plan_run_id=plan_run_id,
            station_id=station_id,
            run_kind=run_kind,
            label=label,
            model=record.model,
            prompt_version=record.prompt_version,
            started_at=record.started_at,
            finished_at=record.finished_at,
            turns=record.turns,
            status=record.status,
            decision=answer.get("decision"),
            move=answer.get("move"),
            reason=storable(answer.get("reason")),
            error=storable(record.error),
            input_tokens=record.input_tokens,
            output_tokens=record.output_tokens,
            cost_usd=decimal.Decimal(f"{record.cost_usd:.6f}"),
            messages=storable(record.messages),
        )
    )
    session.add_all(
        tables.ToolCall(
            agent_run_id=record.agent_run_id,
            seq=call.seq,
            tool=storable(call.tool),
            result_id=call.result_id,
            arguments=storable(call.arguments),
            explanation=storable(call.explanation),
            ok=call.ok,
            error=storable(call.error),
            row_count=call.row_count,
            duration_ms=call.duration_ms,
            result=storable(call.result),
        )
        for call in record.tool_calls
    )
