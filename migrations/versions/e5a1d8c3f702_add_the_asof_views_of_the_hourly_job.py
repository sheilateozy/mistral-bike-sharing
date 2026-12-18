"""add the asof views of the hourly job, and hide the run kind from the forecast views

The hourly job's agent reads the database only through schema `asof` (revision
09e155908d2c explains the cut, the barrier and the role). This revision adds
three views for the job's own tables, makes the two forecast views show
one run per clock and no run kind, and takes the run kind out of the forecast
scores view.

Why the run kind is hidden: the agent must never be able to tell whether its run
is live or a replay. A replay is a test of the agent, and an agent that knows it
is being tested may act differently. So no view here shows `run_kind`, `label`,
the ids that lead to a run's own rows (`hour_id`, `agent_run_id`), or
wall-clock times (`saved_at`: in a replay, the present). And each view shows one
run set per clock, picked the same way whoever looks:

- For the job's tables, the hour row of the clock that counts: the live one if
  the clock has one, else the replay with the newest `started_at`. Only finished
  hours count (`ok`), and for the two lists also hours still `running`: the
  lists are written before the station runs start, so a run of the clock's own
  hour reads its own lists. A `missed` hour never counts.
- For the forecast tables, one run per `(as_of, source)`: the live run if there
  is one, else the replay with the newest `started_at`. Its status does not
  matter (the table map tells the agent to use only `ok` runs), so a live run that
  failed shows as failed in a replay too, as it did live.

When a row counts as known at the clock C, per view:

- `asof.needs`, `asof.anomalies`: `clock <= C`. The lists of hour C are built
  from data stamped at or before C, before any station run of that hour.
- `asof.decisions`: `clock < C`, strictly. While a run of hour C looks, the
  other stations of hour C are still being decided; which of them are done is
  timing, not data.
- `asof.forecast_runs`, `asof.forecasts`: `as_of <= C`, as before. `started_at`
  and `finished_at` show only if at or before C, as before.

Every other column of the tables is shown.

Speed: `agent.forecasts` grows by about 1,890 rows per clock hour, so millions
in a few months. The pick of one run per `(as_of, source)` is a join on
`forecast_run_id` and `as_of` to a DISTINCT ON over `agent.forecast_runs`, which
holds one row per run (2 sources a clock hour: about 17,500 a year). A caller's
`WHERE station_id = ... AND as_of = ...` reaches inside the barrier, because `=`
on a bigint and on a timestamptz is leakproof, so `agent.forecasts` is read
through its index on `(station_id, target_ts)` or `(as_of)`. Through the join on
`as_of`, the same `as_of = ...` also reaches the runs. A test (test_asof_hourly_job)
checks the plan names an index.

Known limits, left as they are:

- `asof.plans` still shows `run_kind` and `label`: it is the nightly agent's and
  is not changed here. `asof.forecast_scores` loses `run_kind` and, like
  `asof.forecasts`, shows only the runs `asof.forecast_runs` shows.
- An anomaly's `forecast_run_id` is shown. When a replay's own forecast run is
  hidden behind a live run of the same `as_of`, that id is not in
  `asof.forecast_runs`.

Every statement can run again over itself, so this revision is safe to re-apply.
Going back drops the three views and puts the two forecast views back exactly
as revision 09e155908d2c made them.

Revision ID: e5a1d8c3f702
Revises: b7e2c4a91f30
Create Date: 2026-12-14 15:30:00.000000
"""

from collections.abc import Sequence

import alembic.op as op

# ruff: noqa: S608 - every statement is built from the fixed names and queries in this file

# Revision identifiers, used by Alembic.
revision: str = "e5a1d8c3f702"
down_revision: str | Sequence[str] | None = "b7e2c4a91f30"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA = "asof"
ROLE = "llm_asof_ro"
# The run's clock, as the views read it. Without the missing-ok flag, an unset clock raises.
CLOCK = "current_setting('velib.as_of')::timestamptz"


def _counts(row: str, statuses: str) -> str:
    """A condition that `row` belongs to the hour row that counts for its clock.

    The subquery finds the hour rows of the clock through the unique index on
    `(clock, run_kind, coalesce(label, ''))`; a clock has a few at most.
    """
    return f"""{row}.hour_id = (
    SELECT hour.hour_id
    FROM agent.agent_hours AS hour
    WHERE hour.clock = {row}.clock AND hour.status IN ({statuses})
    ORDER BY hour.run_kind = 'live' DESC, hour.started_at DESC, hour.hour_id
    LIMIT 1
)"""


# The run that counts for each (as_of, source), known at C.
SHOWN_RUNS = f"""
SELECT DISTINCT ON (run.as_of, run.source) run.*
FROM agent.forecast_runs AS run
WHERE run.as_of <= {CLOCK}
ORDER BY run.as_of, run.source, run.run_kind = 'live' DESC, run.started_at DESC,
         run.forecast_run_id
"""

# View name -> the query after AS. Every name is written in full, so a view never
# depends on the search path it was made under.
VIEWS = {
    "needs": f"""
SELECT need.clock,
       need.station_id,
       need.status,
       need.rank,
       need.name,
       need.bikes_now,
       need.docks,
       need.direction,
       need.bikes_needed,
       need.by_when,
       need.deadline_ts,
       need.chance,
       need.riders_expected,
       need.steps,
       need.state,
       need.threshold,
       need.sizing_rule
FROM agent.needs AS need
WHERE need.clock <= {CLOCK}
  AND {_counts("need", "'ok', 'running'")}
""",
    "anomalies": f"""
SELECT anomaly.clock,
       anomaly.station_id,
       anomaly.kind,
       anomaly.forecast_run_id,
       anomaly.trips_real,
       anomaly.trips_bottom,
       anomaly.trips_middle,
       anomaly.trips_top,
       anomaly.pickups_real,
       anomaly.pickups_bottom,
       anomaly.pickups_middle,
       anomaly.pickups_top,
       anomaly.outcome,
       -- The verdict is written when the station's run ends, after the clock: a
       -- run at C never sees it for C itself, live or in a replay of a live hour.
       CASE WHEN anomaly.clock < {CLOCK} THEN anomaly.explained END AS explained
FROM agent.anomalies AS anomaly
WHERE anomaly.clock <= {CLOCK}
  AND {_counts("anomaly", "'ok', 'running'")}
""",
    "decisions": f"""
SELECT decision.clock,
       decision.station_id,
       decision.source,
       decision.on_need_list,
       decision.anomaly_fired,
       decision.decision,
       decision.direction,
       decision.bikes_needed,
       decision.by_when,
       decision.deadline_ts,
       decision.reason,
       decision.reports,
       decision.note_for_next_run
FROM agent.decisions AS decision
WHERE decision.clock < {CLOCK}
  AND {_counts("decision", "'ok'")}
""",
    # Columns as in revision 09e155908d2c, less run_kind and label.
    "forecast_runs": f"""
SELECT shown.forecast_run_id,
       shown.source,
       shown.model,
       shown.settings,
       shown.as_of,
       CASE WHEN shown.started_at <= {CLOCK} THEN shown.started_at END AS started_at,
       CASE WHEN shown.finished_at <= {CLOCK} THEN shown.finished_at END AS finished_at,
       shown.status
FROM ({SHOWN_RUNS}) AS shown
""",
    # Joined on as_of too, so a caller's `as_of = ...` reaches the runs as well.
    "forecasts": f"""
SELECT forecast.forecast_run_id,
       forecast.source,
       forecast.as_of,
       forecast.station_id,
       forecast.target,
       forecast.target_ts,
       forecast.hours_ahead,
       forecast.level,
       forecast.value
FROM agent.forecasts AS forecast
JOIN ({SHOWN_RUNS}) AS shown
  ON shown.forecast_run_id = forecast.forecast_run_id AND shown.as_of = forecast.as_of
WHERE forecast.as_of <= {CLOCK}
""",
    # The cut of revision 09e155908d2c, less run_kind, for the runs `forecasts` shows.
    "forecast_scores": f"""
SELECT score.forecast_run_id,
       score.source,
       score.as_of,
       score.station_id,
       score.target,
       score.target_ts,
       score.hours_ahead,
       score.actual,
       score.middle,
       score.error
FROM agent.forecast_scores AS score
JOIN ({SHOWN_RUNS}) AS shown
  ON shown.forecast_run_id = score.forecast_run_id AND shown.as_of = score.as_of
WHERE score.as_of <= {CLOCK} AND score.target_ts <= {CLOCK}
""",
}

# The three forecast views exactly as revision 09e155908d2c made them, for going back.
OLD_VIEWS = {
    "forecast_runs": f"""
SELECT forecast_run_id,
       source,
       model,
       settings,
       as_of,
       run_kind,
       label,
       CASE WHEN started_at <= {CLOCK} THEN started_at END AS started_at,
       CASE WHEN finished_at <= {CLOCK} THEN finished_at END AS finished_at,
       status
FROM agent.forecast_runs
WHERE as_of <= {CLOCK}
""",
    "forecasts": f"""
SELECT * FROM agent.forecasts WHERE as_of <= {CLOCK}
""",
    "forecast_scores": f"""
SELECT * FROM agent.forecast_scores WHERE as_of <= {CLOCK} AND target_ts <= {CLOCK}
""",
}


def _create(views: dict[str, str]) -> None:
    """Make each view, as a barrier that reads with its owner's rights, and let the role read it.

    A view whose columns change can't be replaced in place, so each one is dropped
    first. No other view reads these.
    """
    for name, query in views.items():
        op.execute(f"DROP VIEW IF EXISTS {SCHEMA}.{name}")
        op.execute(
            f"CREATE VIEW {SCHEMA}.{name}"
            f" WITH (security_barrier = true, security_invoker = false) AS {query}"
        )
    op.execute(f"GRANT SELECT ON {', '.join(f'{SCHEMA}.{name}' for name in views)} TO {ROLE}")


def upgrade() -> None:
    """Add the job's three views and make the three forecast views hide the run kind."""
    # Making a view takes a light lock on the tables it reads; writers don't block it.
    # The limit is for whatever else might hold one of them.
    op.execute("SET LOCAL lock_timeout = '5s'")
    _create(VIEWS)


def downgrade() -> None:
    """Drop the job's three views and put the old forecast views back."""
    op.execute("SET LOCAL lock_timeout = '5s'")
    for name in ("needs", "anomalies", "decisions"):
        op.execute(f"DROP VIEW IF EXISTS {SCHEMA}.{name}")
    _create(OLD_VIEWS)
