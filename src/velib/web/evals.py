"""The page's reads of agent.evals: each run's score and the day's running total.

The eval build owns agent.evals: its migration, its model and its writer. Until those
land, the page describes the columns it reads here, as the spec lists them. A database
without the table, or a run without a row, has no score yet, and the page shows none.
"""

import datetime
import uuid
from collections.abc import Sequence
from typing import Any, Final

import pydantic
import sqlalchemy
import sqlalchemy.dialects.postgresql
import sqlalchemy.ext.asyncio

from velib.agent.tables import RunKind
from velib.web import schemas

type Session = sqlalchemy.ext.asyncio.AsyncSession

MOVE_SAVES: Final = "move_saves"
DAY_SAVES_SO_FAR: Final = "day_saves_so_far"

EVALS: Final = sqlalchemy.Table(
    "evals",
    sqlalchemy.MetaData(schema="agent"),
    sqlalchemy.Column("metric", sqlalchemy.Text),
    sqlalchemy.Column("agent_run_id", sqlalchemy.Uuid),
    sqlalchemy.Column("run_kind", sqlalchemy.Text),
    sqlalchemy.Column("label", sqlalchemy.Text),
    sqlalchemy.Column("paris_day", sqlalchemy.Date),
    sqlalchemy.Column("clock", sqlalchemy.DateTime(timezone=True)),
    sqlalchemy.Column("value", sqlalchemy.Numeric),
    sqlalchemy.Column("details", sqlalchemy.dialects.postgresql.JSONB),
    sqlalchemy.Column("judged_by", sqlalchemy.Text),
    sqlalchemy.Column("created_at", sqlalchemy.DateTime(timezone=True)),
)

_WHEN: Final = pydantic.TypeAdapter(datetime.datetime | None)


async def present(session: Session) -> bool:
    """Whether this database has agent.evals yet."""
    name = sqlalchemy.literal("agent.evals", sqlalchemy.Text)
    found = await session.scalar(
        sqlalchemy.select(sqlalchemy.func.to_regclass(name).cast(sqlalchemy.Text))
    )
    return found is not None


def _same_set(kind: RunKind, label: str | None) -> sqlalchemy.ColumnElement[bool]:
    """Rows of run set (`kind`, `label`): live has no label."""
    return sqlalchemy.and_(
        EVALS.c.run_kind == kind,
        EVALS.c.label.is_(None) if label is None else EVALS.c.label == label,
    )


def _score(value: Any, details: dict[str, Any] | None) -> schemas.MoveScore | None:
    """A move_saves row as the page shows it; None when the hour couldn't be scored."""
    if value is None:
        return None
    details = details or {}
    outcome = details.get("outcome")
    known = outcome if outcome in ("empty", "full") else None
    return schemas.MoveScore(
        saves=float(value),
        outcome=known,
        outcome_at=_WHEN.validate_python(details.get("outcome_at")) if known else None,
    )


async def move_scores(
    session: Session, kind: RunKind, run_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, schemas.MoveScore]:
    """The score of each run in `run_ids` that has one: its newest move_saves row."""
    if not run_ids or not await present(session):
        return {}
    rows = await session.execute(
        sqlalchemy.select(EVALS.c.agent_run_id, EVALS.c.value, EVALS.c.details)
        .where(
            EVALS.c.metric == MOVE_SAVES,
            EVALS.c.run_kind == kind,
            EVALS.c.agent_run_id.in_(run_ids),
        )
        .ext(sqlalchemy.dialects.postgresql.distinct_on(EVALS.c.agent_run_id))
        .order_by(EVALS.c.agent_run_id, EVALS.c.created_at.desc())
    )
    scores = {run_id: _score(value, details) for run_id, value, details in rows}
    return {run_id: score for run_id, score in scores.items() if score is not None}


async def day_saves_so_far(
    session: Session, kind: RunKind, label: str | None, clock: datetime.datetime
) -> float | None:
    """The set's riders saved from the day's first hour to the end of hour `clock`."""
    if not await present(session):
        return None
    value = await session.scalar(
        sqlalchemy.select(EVALS.c.value)
        .where(
            EVALS.c.metric == DAY_SAVES_SO_FAR,
            _same_set(kind, label),
            EVALS.c.clock == clock,
        )
        .order_by(EVALS.c.created_at.desc())
        .limit(1)
    )
    return None if value is None else float(value)
