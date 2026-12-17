"""Which saved run sets each source shows: the one place that rule lives.

The live tab shows the assignment week: the live job's set, plus the past sets, the
replays of the week's hours before the live job started, saved with their true times
under labels that start with `PAST_PREFIX`. The development tab shows every other
replay set. Rows keep their true run kind and label; only what each tab reads changes.
"""

import collections
import datetime
from typing import Final

import sqlalchemy
import sqlalchemy.ext.asyncio
import sqlalchemy.orm

from velib.agent.tables import AgentHour, RunKind
from velib.web import schemas

type Session = sqlalchemy.ext.asyncio.AsyncSession
type Column[T] = sqlalchemy.orm.InstrumentedAttribute[T] | sqlalchemy.Column[T]

PAST_PREFIX: Final = "past-"
PARIS: Final = "Europe/Paris"


def is_past(label: str | None) -> bool:
    """Whether `label` names a past set of the assignment week."""
    return label is not None and label.startswith(PAST_PREFIX)


def shows(source: schemas.SourceName, run_kind: str, label: str | None) -> bool:
    """Whether `source` shows the run set (`run_kind`, `label`)."""
    if source == "live":
        return (run_kind == RunKind.LIVE and label is None) or (
            run_kind == RunKind.REPLAY and is_past(label)
        )
    return run_kind == RunKind.REPLAY and not is_past(label)


def shown(
    source: schemas.SourceName, run_kind: Column[str], label: Column[str | None]
) -> sqlalchemy.ColumnElement[bool]:
    """The filter `shows` as SQL, on a table's run kind and label columns."""
    past = sqlalchemy.and_(run_kind == RunKind.REPLAY, label.startswith(PAST_PREFIX))
    if source == "live":
        return sqlalchemy.or_(sqlalchemy.and_(run_kind == RunKind.LIVE, label.is_(None)), past)
    # A NULL label is no past set: coalesce so NOT LIKE doesn't drop the row as unknown.
    return sqlalchemy.and_(
        run_kind == RunKind.REPLAY,
        sqlalchemy.not_(sqlalchemy.func.coalesce(label, "").startswith(PAST_PREFIX)),
    )


async def past_days(session: Session) -> dict[datetime.date, list[str]]:
    """Each Paris day a past set has an hour on, with those sets' labels.

    On such a day the past set's scores stand for the whole day: its scorer joins in
    the live hours of that day (`python -m velib.evals --write-scores --with-live`).
    """
    day: sqlalchemy.ColumnElement[datetime.date] = sqlalchemy.cast(
        sqlalchemy.func.timezone(PARIS, AgentHour.clock), sqlalchemy.Date
    )
    found = await session.execute(
        sqlalchemy.select(day, AgentHour.label)
        .where(AgentHour.run_kind == RunKind.REPLAY, AgentHour.label.startswith(PAST_PREFIX))
        .distinct()
        .order_by(day, AgentHour.label)
    )
    days: dict[datetime.date, list[str]] = collections.defaultdict(list)
    for paris_day, label in found:
        # The query keeps past labels only, so none is NULL.
        if label is not None:
            days[paris_day].append(label)
    return dict(days)
