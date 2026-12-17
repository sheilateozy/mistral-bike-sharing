"""The page's read of agent.evals: the day's running total above the map.

The eval build owns agent.evals: its migration, its model and its writer. The page
describes the columns it reads here. A database without the
table, or an hour without a row, has no total yet, and the page shows none.
"""

import datetime
import math
from collections.abc import Sequence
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

    A table the login may not read counts as no table: the page then shows no total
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


def _same_sets(kind: RunKind, labels: Sequence[str]) -> sqlalchemy.ColumnElement[bool]:
    """Rows of the run sets (`kind`, each of `labels`); no label is the live set's NULL."""
    return sqlalchemy.and_(
        EVALS.c.run_kind == kind,
        EVALS.c.label.in_(labels) if labels else EVALS.c.label.is_(None),
    )


async def day_saves_so_far(
    session: Session, kind: RunKind, labels: Sequence[str], clock: datetime.datetime
) -> float | None:
    """The sets' riders saved from the day's first hour to the end of hour `clock`.

    No label is the live set. The newest row counts.
    """
    if not await present(session):
        return None
    value = await session.scalar(
        sqlalchemy.select(EVALS.c.value)
        .where(
            EVALS.c.metric == DAY_SAVES_SO_FAR,
            _same_sets(kind, labels),
            EVALS.c.clock == clock,
        )
        .order_by(EVALS.c.created_at.desc())
        .limit(1)
    )
    return None if value is None or not math.isfinite(value) else float(value)
