"""The page's reads of agent.evals: each run's score and the day's running total.

The eval build owns agent.evals: its migration, its model and its writer. Until those
land, the page describes the columns it reads here, as the spec lists them. A database
without the table, or a run without a row, has no score yet, and the page shows none.
"""

import datetime
import logging
import math
import uuid
from collections.abc import Sequence
from typing import Any, Final, Literal

import pydantic
import sqlalchemy
import sqlalchemy.dialects.postgresql
import sqlalchemy.ext.asyncio

from velib.agent.tables import RunKind
from velib.web import schemas

type Session = sqlalchemy.ext.asyncio.AsyncSession

logger = logging.getLogger(__name__)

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

# A time with its offset: one without would read as the browser's own time.
_WHEN: Final = pydantic.TypeAdapter(pydantic.AwareDatetime)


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


def _trouble(
    run_id: uuid.UUID, details: object
) -> tuple[Literal["empty", "full"], datetime.datetime] | None:
    """The real trouble a move_saves row records, if the page can read it.

    Another session writes these rows. A detail the page can't read loses only the
    line under the score, with one warning, never the hour.
    """
    if details is None:
        return None
    if not isinstance(details, dict):
        logger.warning("Score of run %s: details are not an object, line left out", run_id)
        return None
    outcome, outcome_at = details.get("outcome"), details.get("outcome_at")
    if outcome is None:
        return None
    if outcome not in ("empty", "full"):
        logger.warning("Score of run %s: unknown outcome %r, line left out", run_id, outcome)
        return None
    try:
        return outcome, _WHEN.validate_python(outcome_at)
    except pydantic.ValidationError:
        logger.warning(
            "Score of run %s: unreadable outcome_at %r, line left out", run_id, outcome_at
        )
        return None


def _score(run_id: uuid.UUID, value: Any, details: object) -> schemas.MoveScore | None:
    """A move_saves row as the page shows it; None when the hour couldn't be scored."""
    if value is None or not math.isfinite(value):
        return None
    trouble = _trouble(run_id, details)
    return schemas.MoveScore(
        saves=float(value),
        outcome=trouble[0] if trouble else None,
        outcome_at=trouble[1] if trouble else None,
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
    scores = {run_id: _score(run_id, value, details) for run_id, value, details in rows}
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
    return None if value is None or not math.isfinite(value) else float(value)
