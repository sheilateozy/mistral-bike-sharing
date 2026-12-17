"""Write score rows to `agent.evals`, replacing any row with the same key.

A run's row is keyed by (metric, agent_run_id), every other row by (metric, run_kind,
label, paris_day, clock); each key is a partial unique index (see `evals_table`), and one
INSERT ... ON CONFLICT can name only one, so the two kinds go in two statements, in
one transaction. A replaced row takes the new value, details, judge and time. A value
goes as the decimal of the float's shortest round-trip form, `repr` (a float8 cast
would keep only 15 digits).

A written row of the live set changes only after the collector's rebuild of the
newest hour or a retried agent hour (see `score_writer`). Any change is written, with a
warning naming the row and its old and new value, so a change with neither cause
shows up in the logs.
"""

import dataclasses
import datetime
import decimal
from collections.abc import Sequence
from typing import Any

import sqlalchemy
import sqlalchemy.dialects.postgresql
import sqlalchemy.ext.asyncio
import structlog

from velib.evals.saving import evals_table
from velib.evals.saving.evals_table import Eval
from velib.evals.saving.score_rows import EvalRow

log = structlog.get_logger()


async def save_rows(
    session_factory: sqlalchemy.ext.asyncio.async_sessionmaker[sqlalchemy.ext.asyncio.AsyncSession],
    rows: Sequence[EvalRow],
) -> int:
    """Upsert `rows`; gives how many were written. Refuses a metric not in `evals_table.METRICS`."""
    unknown = sorted({row.metric for row in rows} - set(evals_table.METRICS))
    if unknown:
        raise ValueError(f"no metric of the spec is named {', '.join(unknown)}")
    by_key = (
        (
            [row for row in rows if row.agent_run_id is not None],
            evals_table.RUN_KEY,
            evals_table.RUN_ROW,
        ),
        (
            [row for row in rows if row.agent_run_id is None],
            evals_table.SET_KEY,
            evals_table.SET_ROW,
        ),
    )
    for kind, key, _ in by_key:
        keys = [_key(row, key) for row in kind]
        if len(set(keys)) < len(keys):
            raise ValueError(f"a key of {', '.join(key)} comes twice in one write")
    async with session_factory() as session, session.begin():
        for kind, key, where in by_key:
            if not kind:
                continue
            await _warn_of_live_changes(session, kind, key, where)
            insert = sqlalchemy.dialects.postgresql.insert(Eval).values(
                [_values(row) for row in kind]
            )
            await session.execute(
                insert.on_conflict_do_update(
                    index_elements=list(key),
                    index_where=where,
                    set_={
                        "value": insert.excluded.value,
                        "details": insert.excluded.details,
                        "judged_by": insert.excluded.judged_by,
                        "created_at": sqlalchemy.func.now(),
                    },
                )
            )
    return len(rows)


async def _warn_of_live_changes(
    session: sqlalchemy.ext.asyncio.AsyncSession,
    rows: Sequence[EvalRow],
    key: tuple[str, ...],
    where: sqlalchemy.ColumnElement[bool],
) -> None:
    """Warn of each live row whose stored value the write is about to change.

    The collector's rebuild of the newest hour (none of 108,275 station-hours over 71
    live hours to 16 Dec 2026) and a retried agent hour change one on purpose; any
    other change breaks `score_writer`'s live assumption.
    """
    live = {_key(row, key): _values(row)["value"] for row in rows if row.run_kind == "live"}
    if not live:
        return
    columns = [getattr(Eval, column) for column in key]
    # Only the stored rows these could replace: their runs, or their days.
    near = (
        Eval.agent_run_id.in_({row.agent_run_id for row in rows if row.run_kind == "live"})
        if "agent_run_id" in key
        else Eval.paris_day.in_({row.paris_day for row in rows if row.run_kind == "live"})
    )
    stored = await session.execute(
        sqlalchemy.select(*columns, Eval.value).where(
            where, near, Eval.metric.in_({row.metric for row in rows})
        )
    )
    for *found, old in stored:
        found_key = tuple(found)
        if found_key in live and live[found_key] != old:
            log.warning(
                "eval_live_row_changed",
                metric=found_key[0],
                key=[_text(part) for part in found_key[1:]],
                old=None if old is None else str(old),
                new=None if live[found_key] is None else str(live[found_key]),
            )


def _key(row: EvalRow, key: tuple[str, ...]) -> tuple[Any, ...]:
    return tuple(getattr(row, column) for column in key)


def _text(part: object) -> str | None:
    """A key part for the log: a day or time in ISO 8601 (UTC for a time), else its text."""
    if isinstance(part, datetime.datetime):
        return part.astimezone(datetime.UTC).isoformat()
    if isinstance(part, datetime.date):
        return part.isoformat()
    return None if part is None else str(part)


def _values(row: EvalRow) -> dict[str, Any]:
    """The row's columns, its value as the decimal of the float's shortest round-trip form."""
    values = dataclasses.asdict(row)
    if row.value is not None:
        values["value"] = decimal.Decimal(repr(row.value))
    return values
