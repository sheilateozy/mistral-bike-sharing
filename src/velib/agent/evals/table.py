"""The score rows the eval job writes and the activity page reads: `agent.evals`.

One row per score. A row about one run carries `agent_run_id`; a row about a run set,
a day or an hour of a day carries none and is keyed by `run_kind`, `label` (NULL for
live), `paris_day` and `clock` (the hour's start). Each kind of key is unique for its
metric, through two partial unique indexes, so the writer upserts: a re-run replaces a
row and never adds a second. `eval_id` is only the row's own key.

No LLM role may read the table: the agent must never see how its moves scored. A
run's rows go when the run is deleted.
"""

import datetime
import decimal
import uuid
from typing import Any, Final

import sqlalchemy
import sqlalchemy.dialects.postgresql
import sqlalchemy.orm

from velib.agent.tables import SCHEMA, RunKind
from velib.models import TIMESTAMPTZ, Base

# Every metric the spec names; only move_saves and day_saves_so_far are written today.
# The writer refuses any other name; the table only refuses an empty one, so a name
# that changes needs no migration.
METRICS: Final = (
    "move_saves",
    "code_saves",
    "day_saves_so_far",
    "day_saves",
    "period_saves",
    "per_decision",
    "flags_in_time",
    "forecast_accuracy",
    "forecast_chances",
    "grounding",
    "trace_judge",
)
RUN_KEY: Final = ("metric", "agent_run_id")
SET_KEY: Final = ("metric", "run_kind", "label", "paris_day", "clock")
# Which rows each key covers: a run's rows, and every other row.
RUN_ROW: Final = sqlalchemy.column("agent_run_id").is_not(None)
SET_ROW: Final = sqlalchemy.column("agent_run_id").is_(None)


def _known(column: str, values: tuple[str, ...], name: str) -> sqlalchemy.CheckConstraint:
    """A CHECK that `column` holds one of `values`."""
    listed = ", ".join(f"'{value}'" for value in values)
    return sqlalchemy.CheckConstraint(f"{column} IN ({listed})", name=name)


class Eval(Base):
    """One score row; see the module docstring for its keys."""

    __tablename__ = "evals"
    __table_args__ = (
        sqlalchemy.CheckConstraint("metric <> ''", name="metric_not_empty"),
        _known("run_kind", tuple(RunKind), "run_kind_known"),
        sqlalchemy.Index(
            "evals_run_key",
            *RUN_KEY,
            unique=True,
            postgresql_where=RUN_ROW,
        ),
        sqlalchemy.Index(
            "evals_set_key",
            *SET_KEY,
            unique=True,
            postgresql_where=SET_ROW,
            postgresql_nulls_not_distinct=True,
        ),
        {"schema": SCHEMA},
    )

    eval_id: sqlalchemy.orm.Mapped[int] = sqlalchemy.orm.mapped_column(
        sqlalchemy.BigInteger, sqlalchemy.Identity(always=True), primary_key=True
    )
    metric: sqlalchemy.orm.Mapped[str]
    agent_run_id: sqlalchemy.orm.Mapped[uuid.UUID | None] = sqlalchemy.orm.mapped_column(
        sqlalchemy.ForeignKey(f"{SCHEMA}.agent_runs.agent_run_id", ondelete="CASCADE")
    )
    run_kind: sqlalchemy.orm.Mapped[str]
    label: sqlalchemy.orm.Mapped[str | None]
    paris_day: sqlalchemy.orm.Mapped[datetime.date | None]
    clock: sqlalchemy.orm.Mapped[datetime.datetime | None] = sqlalchemy.orm.mapped_column(
        TIMESTAMPTZ
    )
    value: sqlalchemy.orm.Mapped[decimal.Decimal | None] = sqlalchemy.orm.mapped_column(
        sqlalchemy.Numeric
    )
    details: sqlalchemy.orm.Mapped[dict[str, Any] | None] = sqlalchemy.orm.mapped_column(
        sqlalchemy.dialects.postgresql.JSONB(none_as_null=True)
    )
    judged_by: sqlalchemy.orm.Mapped[str | None]
    created_at: sqlalchemy.orm.Mapped[datetime.datetime] = sqlalchemy.orm.mapped_column(
        TIMESTAMPTZ, server_default=sqlalchemy.func.now()
    )
