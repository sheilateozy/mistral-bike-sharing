"""hide the forecast run details that tell a replay apart, and show a run that finished ok first

The hourly job's agent must never be able to tell a live run from a replay
(revision e5a1d8c3f702 explains why). `asof.forecast_runs` still showed four
columns that can:

- `settings`: a back-filled run's settings JSON has another shape than a live run's.
- `started_at`, `finished_at`: a live run starts seconds after its `as_of`; a
  back-filled one starts hours or days later.
- `model`: its string may differ between a live and a back-filled run.

None of them is used by the agent's prompt or examples, so this revision drops
them. `asof.forecast_runs` now shows `forecast_run_id`, `source`, `as_of` and
`status` only.

It also changes which run counts for each `(as_of, source)`: one that finished
`ok` first, then the live one, then the replay with the newest `started_at`.
Before, status did not count, so a failed live run hid an `ok` replay of the same
clock while the job itself planned on the `ok` run. With no `ok` run at all, the
pick is as before. `asof.forecasts` and `asof.forecast_scores` show the runs this
pick shows, so all three views are made again.

Every statement can run again over itself. Going back puts the three views back
exactly as revision e5a1d8c3f702 made them.

Revision ID: adeb005ed167
Revises: e5a1d8c3f702
Create Date: 2026-12-15 12:00:00.000000
"""

from collections.abc import Sequence

import alembic.op as op

# ruff: noqa: S608 - every statement is built from the fixed names and queries in this file

# Revision identifiers, used by Alembic.
revision: str = "adeb005ed167"
down_revision: str | Sequence[str] | None = "e5a1d8c3f702"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA = "asof"
ROLE = "llm_asof_ro"
# The run's clock, as the views read it. Without the missing-ok flag, an unset clock raises.
CLOCK = "current_setting('velib.as_of')::timestamptz"


def _shown_runs(ok_first: bool) -> str:
    """The run that counts for each (as_of, source), known at C; `ok_first` puts finished runs first."""
    first = "run.status = 'ok' DESC, " if ok_first else ""
    return f"""
SELECT DISTINCT ON (run.as_of, run.source) run.*
FROM agent.forecast_runs AS run
WHERE run.as_of <= {CLOCK}
ORDER BY run.as_of, run.source, {first}run.run_kind = 'live' DESC, run.started_at DESC,
         run.forecast_run_id
"""


def _forecasts(shown: str) -> str:
    """The forecasts of the shown runs; joined on as_of too, so `as_of = ...` reaches the runs."""
    return f"""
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
JOIN ({shown}) AS shown
  ON shown.forecast_run_id = forecast.forecast_run_id AND shown.as_of = forecast.as_of
WHERE forecast.as_of <= {CLOCK}
"""


def _scores(shown: str) -> str:
    """The scores of the shown runs, cut at C, without the run kind."""
    return f"""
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
JOIN ({shown}) AS shown
  ON shown.forecast_run_id = score.forecast_run_id AND shown.as_of = score.as_of
WHERE score.as_of <= {CLOCK} AND score.target_ts <= {CLOCK}
"""


NEW_SHOWN = _shown_runs(ok_first=True)
VIEWS = {
    "forecast_runs": f"""
SELECT shown.forecast_run_id,
       shown.source,
       shown.as_of,
       shown.status
FROM ({NEW_SHOWN}) AS shown
""",
    "forecasts": _forecasts(NEW_SHOWN),
    "forecast_scores": _scores(NEW_SHOWN),
}

# The three views exactly as revision e5a1d8c3f702 made them, for going back.
OLD_SHOWN = _shown_runs(ok_first=False)
OLD_VIEWS = {
    "forecast_runs": f"""
SELECT shown.forecast_run_id,
       shown.source,
       shown.model,
       shown.settings,
       shown.as_of,
       CASE WHEN shown.started_at <= {CLOCK} THEN shown.started_at END AS started_at,
       CASE WHEN shown.finished_at <= {CLOCK} THEN shown.finished_at END AS finished_at,
       shown.status
FROM ({OLD_SHOWN}) AS shown
""",
    "forecasts": _forecasts(OLD_SHOWN),
    "forecast_scores": _scores(OLD_SHOWN),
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
    """Drop the run details that tell a replay apart, and show an ok run first."""
    # Making a view takes a light lock on the tables it reads; writers don't block it.
    # The limit is for whatever else might hold one of them.
    op.execute("SET LOCAL lock_timeout = '5s'")
    _create(VIEWS)


def downgrade() -> None:
    """Put the three forecast views back as revision e5a1d8c3f702 made them."""
    op.execute("SET LOCAL lock_timeout = '5s'")
    _create(OLD_VIEWS)
