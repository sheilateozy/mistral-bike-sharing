"""index forecasts for hourly runs

Two indexes on `agent.forecasts`, for one forecast run an hour instead of one a
night:

- `(station_id, target_ts)`: "what was forecast for this station's hour", the
  scorer's join to `station_hourly_model` and the agent's reads by station. The
  primary key starts with `forecast_run_id`, so it can't serve these.
- `(as_of)`: "the newest run at or before the clock", and the cut every view in
  schema `asof` makes (`WHERE as_of <= clock`).

Additive only. A plain CREATE INDEX, inside the revision's transaction, not
CREATE INDEX CONCURRENTLY: a concurrent build can't run in a transaction, so it
would commit half a revision, and a failure after it would leave the database
out of step with `alembic_version`. The table was empty on 14 Dec 2026 and this
revision goes in before the back-fill is loaded, so the build holds its lock
(writes wait, reads don't) for milliseconds. The lock timeout makes it give up
rather than queue behind a long reader. On a full table, build both concurrently
by hand first; `IF NOT EXISTS` then makes this revision a no-op.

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


def upgrade() -> None:
    """Add both indexes."""
    op.execute("SET LOCAL lock_timeout = '5s'")
    for name, columns in INDEXES.items():
        op.create_index(name, "forecasts", columns, schema="agent", if_not_exists=True)


def downgrade() -> None:
    """Drop both indexes."""
    op.execute("SET LOCAL lock_timeout = '5s'")
    for name in INDEXES:
        op.drop_index(name, table_name="forecasts", schema="agent", if_exists=True)
