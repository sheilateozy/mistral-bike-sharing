"""The page's read of agent.evals: the day's running total above the map.

The eval build owns agent.evals: its migration, its model and its writer. The page
describes the columns it reads here, as the spec lists them. A database without the
table, or an hour without a row, has no total yet, and the page shows none.
"""

import datetime
import math
from typing import Final

import sqlalchemy
import sqlalchemy.dialects.postgresql
import sqlalchemy.ext.asyncio

from velib.agent.tables import RunKind

type Session = sqlalchemy.ext.asyncio.AsyncSession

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


async def present(session: Session) -> bool:
    """Whether this database has agent.evals yet, readable by this login.

    A table the login may not read counts as no table: the page then shows no scores
    rather than failing the whole hour.
    """
    name = sqlalchemy.literal("agent.evals", sqlalchemy.Text)
    found = sqlalchemy.func.to_regclass(name)
    readable = await session.scalar(
        sqlalchemy.select(
            sqlalchemy.case(
                (found.is_(None), False),
                else_=sqlalchemy.func.has_table_privilege(found, "SELECT"),
            )
        )
    )
    return bool(readable)


def _same_set(kind: RunKind, label: str | None) -> sqlalchemy.ColumnElement[bool]:
    """Rows of run set (`kind`, `label`): live has no label."""
    return sqlalchemy.and_(
        EVALS.c.run_kind == kind,
        EVALS.c.label.is_(None) if label is None else EVALS.c.label == label,
    )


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
    return None if value is None or not math.isfinite(value) else float(value)
