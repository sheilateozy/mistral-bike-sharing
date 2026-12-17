"""station role: read only the tables the agent is told about

`llm_asof_station_ro` could read every `asof` view. The agent's `query_data` text now
names 8 tables and one join helper, and says nothing of the others, but a guessed name
would still have worked. The guess mattered most in five views that show one run for
each hour, the live one or else the newest replay: `forecast_runs`, `forecasts`,
`needs`, `anomalies` and `decisions`. A development day run on the live database
(scripts/runs/dev_day.sh) saves replays for hours with no live run, so there a live run of
the agent could have read a development run's answers as the station's history.

So the role keeps the nine it is told of and loses the rest. The job's start-up check
(velib/agent/job/setup/check_login.py) holds the same list. The views stay for other readers.

It takes no lock on a table: REVOKE changes only the views' rights.

Revision ID: a7d35c1e9f48
Revises: affb63bd59f5
Create Date: 2026-12-17 02:30:00.000000
"""

from collections.abc import Sequence

import alembic.op as op

# ruff: noqa: S608 - every statement is built from the fixed names in this file

# Revision identifiers, used by Alembic.
revision: str = "a7d35c1e9f48"
down_revision: str | Sequence[str] | None = "affb63bd59f5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ROLE = "llm_asof_station_ro"
# Readable until now, and never named to the agent.
UNTOLD = (
    "asof.forecast_runs",
    "asof.forecasts",
    "asof.needs",
    "asof.anomalies",
    "asof.decisions",
    "asof.network_hourly",
    "asof.station_neighbours_hourly",
    "asof.weather_forecasts_hourly",
)


def upgrade() -> None:
    """Take the untold views away."""
    op.execute("SET LOCAL lock_timeout = '5s'")
    for view in UNTOLD:
        op.execute(f"REVOKE SELECT ON {view} FROM {ROLE}")


def downgrade() -> None:
    """Grant them again."""
    op.execute("SET LOCAL lock_timeout = '5s'")
    for view in UNTOLD:
        op.execute(f"GRANT SELECT ON {view} TO {ROLE}")
