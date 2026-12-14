"""hourly forecast runs: indexes and knot levels

Fits `agent.forecasts` to one forecast run an hour instead of one a night.

Two indexes:
- `(station_id, target_ts)`: "what was forecast for this station's hour", the
  scorer's join to `station_hourly_model` and the agent's reads by station. The
  primary key starts with `forecast_run_id`, so it can't serve these.
- `(as_of)`: "the newest run at or before the clock", and the cut every view in
  schema `asof` makes (`WHERE as_of <= clock`).

One wider check: `level` may now be any of Timestral's 21 quantile knots (0.01,
0.05, 0.10 ... 0.95, 0.99), not only the five a nightly run saves. The five are
among the 21, so every row the old check allowed is still allowed. The hourly
runs keep all 21 for bikes available: the chance that a station fills or empties
is read in the tails.

Additive only. Plain CREATE INDEX and ADD CONSTRAINT inside the revision's
transaction, not CREATE INDEX CONCURRENTLY: a concurrent build can't run in a
transaction, so it would commit half a revision, and a failure after it would
leave the database out of step with `alembic_version`. The table was empty on
14 Dec 2026 and this revision goes in before the back-fill is loaded, so each
step holds its lock for milliseconds. The lock timeout makes it give up rather
than queue behind a long reader. On a full table, build the indexes concurrently
by hand first; `IF NOT EXISTS` then skips them here.

Going back restores the five-level check, which fails while rows at other
levels exist: delete those rows first.

Revision ID: d4628aaecff8
Revises: 09e155908d2c
Create Date: 2026-12-14 07:00:00.000000
"""

from collections.abc import Sequence

import alembic.op as op

# Revision identifiers, used by Alembic.
revision: str = "d4628aaecff8"
down_revision: str | Sequence[str] | None = "09e155908d2c"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Index name -> its columns, on agent.forecasts. The names match `velib.agent.tables`.
INDEXES = {
    "ix_forecasts_station_id_target_ts": ["station_id", "target_ts"],
    "ix_forecasts_as_of": ["as_of"],
}
CHECK = "ck_forecasts_level_known"
FIVE_LEVELS = "level IN (0.10, 0.25, 0.50, 0.75, 0.90)"
KNOTS = (
    "level IN (0.01, 0.05, 0.10, 0.15, 0.20, 0.25, 0.30, 0.35, 0.40, 0.45, 0.50,"
    " 0.55, 0.60, 0.65, 0.70, 0.75, 0.80, 0.85, 0.90, 0.95, 0.99)"
)


def upgrade() -> None:
    """Add both indexes and allow the 21 knots."""
    op.execute("SET LOCAL lock_timeout = '5s'")
    for name, columns in INDEXES.items():
        op.create_index(name, "forecasts", columns, schema="agent", if_not_exists=True)
    op.drop_constraint(op.f(CHECK), "forecasts", schema="agent", type_="check")
    op.create_check_constraint(op.f(CHECK), "forecasts", KNOTS, schema="agent")


def downgrade() -> None:
    """Drop both indexes and allow only the five levels again."""
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.drop_constraint(op.f(CHECK), "forecasts", schema="agent", type_="check")
    op.create_check_constraint(op.f(CHECK), "forecasts", FIVE_LEVELS, schema="agent")
    for name in INDEXES:
        op.drop_index(name, table_name="forecasts", schema="agent", if_exists=True)
