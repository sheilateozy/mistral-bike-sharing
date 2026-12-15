"""Write score rows to `agent.evals`, replacing any row with the same key.

A run's row is keyed by (metric, agent_run_id), every other row by (metric, run_kind,
label, paris_day, clock); each key is a partial unique index (see `table`), and one
INSERT ... ON CONFLICT can name only one, so the two kinds go in two statements, in
one transaction. A replaced row takes the new value, details, judge and time. A value
goes as the decimal of the float's shortest round-trip form, `repr` (a float8 cast
would keep only 15 digits).
"""

import dataclasses
import decimal
from collections.abc import Sequence
from typing import Any

import sqlalchemy
import sqlalchemy.dialects.postgresql
import sqlalchemy.ext.asyncio

from velib.agent.evals import table
from velib.agent.evals.eval_rows import EvalRow
from velib.agent.evals.table import Eval


async def save_rows(
    session_factory: sqlalchemy.ext.asyncio.async_sessionmaker[sqlalchemy.ext.asyncio.AsyncSession],
    rows: Sequence[EvalRow],
) -> int:
    """Upsert `rows`; gives how many were written. Refuses a metric the spec doesn't name."""
    unknown = sorted({row.metric for row in rows} - set(table.METRICS))
    if unknown:
        raise ValueError(f"no metric of the spec is named {', '.join(unknown)}")
    by_key = (
        ([row for row in rows if row.agent_run_id is not None], table.RUN_KEY, table.RUN_ROW),
        ([row for row in rows if row.agent_run_id is None], table.SET_KEY, table.SET_ROW),
    )
    for kind, key, _ in by_key:
        keys = [tuple(getattr(row, column) for column in key) for row in kind]
        if len(set(keys)) < len(keys):
            raise ValueError(f"a key of {', '.join(key)} comes twice in one write")
    async with session_factory() as session, session.begin():
        for kind, key, where in by_key:
            if not kind:
                continue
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


def _values(row: EvalRow) -> dict[str, Any]:
    """The row's columns, its value as the decimal of the float's shortest round-trip form."""
    values = dataclasses.asdict(row)
    if row.value is not None:
        values["value"] = decimal.Decimal(repr(row.value))
    return values
