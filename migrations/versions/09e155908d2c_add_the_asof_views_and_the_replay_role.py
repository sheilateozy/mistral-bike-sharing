"""add the asof views and the replay role

A replay works a past night out again. Its LLM must see the database as it
stood at that night's clock, never a row stamped later: a later row is the
answer it is being tested on. This revision adds schema `asof`: one view per
table the LLM may read, each keeping only the rows known at the clock. Backend
code sets the clock for each query with `set_config('velib.as_of', ..., true)`.
And a role, `llm_asof_ro`, that can read those views and nothing else.

How the views work (PostgreSQL 17, "CREATE VIEW" and "Rules and Privileges"):

- A view reads its tables with its OWNER's rights, unless it is made with
  `security_invoker`. These views are not, so a login in `llm_asof_ro` needs a
  right on the view only, never on a table under it. The owner is the login that
  runs the migrations, which owns the tables.
- Every view is a `security_barrier`. Without it, the planner may run the
  caller's own WHERE before the view's cut, and an error such as a division by
  zero would tell the caller something about a row after the clock.
- Fail closed. `current_setting('velib.as_of')` raises when the setting was never
  set, and gives '' when it was set and then reset in the same session; `''` is
  not a time, so the cast raises. A view never gives all rows for want of a clock.
- A view in `asof` reads only tables, or other views in `asof`. A view of the
  default schema computed over all of history (`station_hourly_model`,
  `station_weather_point`, the hourly weather) is built again here on top of the
  cut tables, so the cut reaches inside it.

When a row counts as known at the clock C, per table:

- `station_status_15min`, `flows_15min`: `ts <= C`. `ts` is the 15-minute mark
  the row is built up to; nothing in it is newer than the mark.
- `station_hourly`, `network_hourly`, `station_neighbours_hourly`: `ts <= C`. `ts`
  is the END of the hour, and each row is built from that hour's 15-minute rows.
- `station_hourly_model`: built here on the three hourly tables, cut at
  `station_hourly.ts <= C`; the other two join on the same hour, so they are
  cut by it. Calendar columns come from `asof.calendar_hourly`.
- `weather_forecasts` (read through `weather_forecasts_hourly`): `fetched_at <= C`,
  the time the forecast reached us, never the time it forecasts.
- `weather_actuals` (read through `weather_actuals_hourly`): `target_time <= C`.
  A step names the END of its 15 minutes, so it can't be known earlier.
- `calendar_days` (read through `calendar_hourly`): not cut. Holidays and school
  holidays are published long ahead, so a future day's row was known at C too.
- `stations`: only stations with a `station_status_15min` row at or before C, so a
  station that opened later does not exist. `listed_at` is left out: it is the
  newest station file's time, which is the present.
- `station_neighbours`: only pairs whose two stations are both in `asof.stations`.
- `station_weather_point`: the stations of `asof.stations`, and the grid of the
  newest forecast fetched at or before C.
- `agent.forecast_runs`, `agent.forecasts`: `as_of <= C`. A run used only data
  stamped at or before its `as_of`, so it was knowable at C. `started_at` and
  `finished_at` are wall-clock times (in a replay, the present) and show only if
  at or before C.
- `agent.forecast_scores`: `as_of <= C` and `target_ts <= C`. A score holds what
  happened in the hour ending at `target_ts`.
- `agent.plans`: `as_of <= C`. The draft is built at `as_of`; the review is not.
  The review's columns (`review`, `final_move`, `reason`, `agent_run_id`) show
  only for a plan at least 12 hours older than C, an earlier night, whose review
  has long ended; a plan of C's own night shows `review = 'pending'` and NULLs, so
  a replay never sees the live review's answer for the same night. A shut or
  silent station's `not_needed` is set by code with the draft, so it shows.
  `published_at` shows only if at or before C.
- `agent.plan_curves`: its plan is in `asof.plans`. The curve is built with the draft.
- `agent.plan_scores`: its plan is in `asof.plans` and the planned day is over:
  midnight in Paris after `plan_date` is at or before C.
- `agent.agent_runs`, `agent.tool_calls`: not here. The table map says they are
  not for reading, and they hold other runs' LLM text and wall-clock times.

Known limits, left as they are:

- Rows that were rewritten after C show their newest values: `stations` (name,
  capacity, place), and `weather_actuals` of the two days before C, which the
  weather service revises. No history of those values is kept.
- The tables become known a little after their stamp (an hour about 8 to 18
  minutes after it ends, a weather step at the next fetch at 50 past). A clock a
  few minutes after a mark sees that mark complete. At the night's 01:30 nothing
  differs, except the actual weather of up to about 45 minutes before C.
- The agent's rows are trusted to honour their own `as_of`. A run's `settings`
  JSON and a replay's `label` are shown as written.
- The cut holds only while the clock stays where the backend set it, and the
  query gate (src/velib/agent/station_agent/tools/check_sql.py) is what keeps it there. A
  query that calls a function in field form, `(x).f`, with a U&-escaped name and
  SQL inside a text (`ts_stat`), gets past the gate, moves the clock, reads rows
  after it and sets it back; its docstring says how. Anyone can also read these
  views' bodies in `pg_views.definition`, which name the clock setting, and a
  replay's search path names this schema. The eval judge, which reads every
  query of every run, is the second guard.

Rule for later revisions: a table or view added to a table map needs its view
here, in a new revision, granted to `llm_asof_ro` by name.

Every statement can run again over itself, so this revision is safe to re-apply.

Revision ID: 09e155908d2c
Revises: 5d48d6a6f74e
Create Date: 2026-12-14 12:00:00.000000
"""

from collections.abc import Sequence

import alembic.op as op

# ruff: noqa: S608 - every statement is built from the fixed names and queries in this file

# Revision identifiers, used by Alembic.
revision: str = "09e155908d2c"
down_revision: str | Sequence[str] | None = "5d48d6a6f74e"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA = "asof"
ROLE = "llm_asof_ro"
# The run's clock, as the views read it. Without the missing-ok flag, an unset clock raises.
CLOCK = "current_setting('velib.as_of')::timestamptz"

# View name -> the query after AS, in creation order. Every name is written in full,
# so a view never depends on the search path it was made under.
VIEWS = {
    "station_status_15min": f"""
SELECT * FROM public.station_status_15min WHERE ts <= {CLOCK}
""",
    "flows_15min": f"""
SELECT * FROM public.flows_15min WHERE ts <= {CLOCK}
""",
    "station_hourly": f"""
SELECT * FROM public.station_hourly WHERE ts <= {CLOCK}
""",
    "network_hourly": f"""
SELECT * FROM public.network_hourly WHERE ts <= {CLOCK}
""",
    "station_neighbours_hourly": f"""
SELECT * FROM public.station_neighbours_hourly WHERE ts <= {CLOCK}
""",
    # As public.calendar_hourly (revision acd15b51044b), not cut. It still reads the
    # clock, so that like every view here it fails without one.
    "calendar_hourly": f"""
SELECT hours.ts,
       paris.paris_date,
       paris.paris_hour,
       paris.weekday,
       days.day_type,
       days.is_public_holiday,
       days.is_school_holiday
FROM (
    SELECT generate_series(
        (SELECT min(day) FROM public.calendar_days)::timestamp AT TIME ZONE 'Europe/Paris'
            + interval '1 hour',
        ((SELECT max(day) FROM public.calendar_days) + 1)::timestamp AT TIME ZONE 'Europe/Paris',
        interval '1 hour'
    ) AS ts
) AS hours
CROSS JOIN LATERAL (
    SELECT (hours.ts - interval '1 hour') AT TIME ZONE 'Europe/Paris' AS started
) AS local
CROSS JOIN LATERAL (
    SELECT local.started::date AS paris_date,
           extract(hour FROM local.started)::smallint AS paris_hour,
           extract(isodow FROM local.started)::smallint AS weekday
) AS paris
JOIN public.calendar_days AS days ON days.day = paris.paris_date
WHERE {CLOCK} IS NOT NULL
""",
    # As public.station_hourly_model (revision c105ed40a7b2), cut at the hour table. The
    # other two tables join on the same hour, so no row of theirs after C can match. Built
    # on the tables, not on the cut views above: a barrier view is
    # never merged into the query around it, and three of them joined here made a 7-day
    # query read every neighbour row (2.8 s against 0.1 s, at live size on a laptop).
    "station_hourly_model": f"""
WITH rule AS (SELECT 45 AS min_minutes_seen, 0.5 AS closed_share_that_hides)
SELECT hour.station_id,
       hour.ts,
       hour.pickups,
       hour.returns,
       hour.flow_marks,
       hour.readings_got - hour.readings_empty AS minutes_with_bike,
       hour.readings_got - hour.readings_full AS minutes_with_dock,
       CASE WHEN hour.flow_marks = 4
                 AND hour.readings_got - hour.readings_empty >= rule.min_minutes_seen
                 AND hour.marks_out_of_service
                     < rule.closed_share_that_hides * hour.status_marks
            THEN hour.pickups * hour.readings_got::double precision
                 / (hour.readings_got - hour.readings_empty)
       END AS pickups_model,
       CASE WHEN hour.flow_marks = 4
                 AND hour.readings_got - hour.readings_full >= rule.min_minutes_seen
                 AND hour.marks_out_of_service
                     < rule.closed_share_that_hides * hour.status_marks
            THEN hour.returns * hour.readings_got::double precision
                 / (hour.readings_got - hour.readings_full)
       END AS returns_model,
       hour.bikes,
       hour.docks,
       hour.marks_out_of_service,
       network.pickups AS network_pickups,
       network.returns AS network_returns,
       network.stations AS network_stations,
       coalesce(around.neighbours, 0) AS neighbours,
       coalesce(around.readings_got, 0) AS neighbour_readings_got,
       coalesce(around.readings_empty, 0) AS neighbour_readings_empty,
       coalesce(around.readings_full, 0) AS neighbour_readings_full,
       coalesce(around.neighbours_out_of_service, 0) AS neighbours_out_of_service,
       calendar.paris_date,
       calendar.paris_hour,
       calendar.weekday,
       calendar.day_type,
       calendar.is_public_holiday,
       calendar.is_school_holiday
FROM public.station_hourly AS hour
CROSS JOIN rule
LEFT JOIN public.network_hourly AS network ON network.ts = hour.ts
LEFT JOIN public.station_neighbours_hourly AS around
       ON around.station_id = hour.station_id AND around.ts = hour.ts
LEFT JOIN asof.calendar_hourly AS calendar ON calendar.ts = hour.ts
WHERE hour.ts <= {CLOCK}
""",
    # As public.weather_actuals_hourly (revision acd15b51044b), on the steps known at C.
    "weather_actuals_hourly": f"""
SELECT point,
       date_bin('1 hour', target_time - interval '15 minutes', timestamptz 'epoch')
           + interval '1 hour' AS ts,
       count(*)::smallint AS steps,
       avg(temperature_c) AS temperature_c,
       sum(precipitation_mm) AS precipitation_mm,
       sum(rain_mm) AS rain_mm,
       avg(wind_speed_kmh) AS wind_speed_kmh,
       max(wind_gusts_kmh) AS wind_gusts_kmh
FROM public.weather_actuals
WHERE target_time <= {CLOCK}
GROUP BY point, 2
""",
    # As public.weather_forecasts_hourly (revision acd15b51044b), on the fetches known at C.
    "weather_forecasts_hourly": f"""
SELECT fetched_at,
       point,
       date_bin('1 hour', target_time - interval '15 minutes', timestamptz 'epoch')
           + interval '1 hour' AS ts,
       count(*)::smallint AS steps,
       avg(temperature_c) AS temperature_c,
       sum(precipitation_mm) AS precipitation_mm,
       sum(rain_mm) AS rain_mm,
       avg(wind_speed_kmh) AS wind_speed_kmh,
       max(wind_gusts_kmh) AS wind_gusts_kmh,
       max(precipitation_probability_pct) AS precipitation_probability_pct
FROM public.weather_forecasts
WHERE fetched_at <= {CLOCK}
GROUP BY fetched_at, point, 3
""",
    "stations": f"""
SELECT station.station_id,
       station.station_code,
       station.name,
       station.latitude,
       station.longitude,
       station.capacity
FROM public.stations AS station
WHERE EXISTS (
    SELECT FROM public.station_status_15min AS status
    WHERE status.station_id = station.station_id AND status.ts <= {CLOCK}
)
""",
    "station_neighbours": """
SELECT pair.station_id, pair.neighbour_id, pair.distance_m
FROM public.station_neighbours AS pair
WHERE pair.station_id IN (SELECT station_id FROM asof.stations)
  AND pair.neighbour_id IN (SELECT station_id FROM asof.stations)
""",
    # As public.station_weather_point (revision acd15b51044b), on the stations and the
    # newest forecast fetch known at C.
    "station_weather_point": f"""
SELECT DISTINCT ON (stations.station_id)
       stations.station_id,
       grid.point
FROM asof.stations
CROSS JOIN (
    SELECT DISTINCT point, latitude, longitude
    FROM public.weather_forecasts
    WHERE fetched_at = (
        SELECT max(fetched_at) FROM public.weather_forecasts WHERE fetched_at <= {CLOCK}
    )
) AS grid
ORDER BY stations.station_id,
         power(stations.latitude - grid.latitude, 2)
             + power((stations.longitude - grid.longitude) * cos(radians(stations.latitude)), 2),
         grid.point
""",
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
    "plans": f"""
SELECT plan.plan_run_id,
       plan.station_id,
       plan.run_kind,
       plan.label,
       plan.as_of,
       plan.plan_date,
       plan.forecast_run_id,
       plan.docks,
       plan.count_at_0130,
       plan.station_state,
       plan.target,
       plan.good_low,
       plan.good_high,
       plan.turned_away_at_count,
       plan.turned_away_at_target,
       plan.anchor_drain_more,
       plan.anchor_fill_more,
       plan.draft_move,
       plan.draft_rule,
       CASE WHEN known.review THEN plan.review ELSE 'pending' END AS review,
       CASE WHEN known.review THEN plan.final_move END AS final_move,
       CASE WHEN known.review THEN plan.reason END AS reason,
       CASE WHEN known.review THEN plan.agent_run_id END AS agent_run_id,
       CASE WHEN known.review AND plan.published_at <= {CLOCK}
            THEN plan.published_at END AS published_at
FROM agent.plans AS plan
CROSS JOIN LATERAL (
    SELECT plan.as_of <= {CLOCK} - interval '12 hours'
           OR plan.review = 'not_needed' AS review
) AS known
WHERE plan.as_of <= {CLOCK}
""",
    "plan_curves": f"""
SELECT curve.*
FROM agent.plan_curves AS curve
WHERE EXISTS (
    SELECT FROM agent.plans AS plan
    WHERE plan.plan_run_id = curve.plan_run_id
      AND plan.station_id = curve.station_id
      AND plan.as_of <= {CLOCK}
)
""",
    "plan_scores": f"""
SELECT score.*
FROM agent.plan_scores AS score
WHERE (score.plan_date + 1)::timestamp AT TIME ZONE 'Europe/Paris' <= {CLOCK}
  AND EXISTS (
    SELECT FROM agent.plans AS plan
    WHERE plan.plan_run_id = score.plan_run_id
      AND plan.station_id = score.station_id
      AND plan.as_of <= {CLOCK}
)
""",
}


def upgrade() -> None:
    """Create schema `asof`, its views, and the role that may read them and nothing else."""
    # Creating a view takes a light lock on the tables it reads; the collector's writes
    # don't block it. The limit is for whatever else might hold one of them.
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute(
        f"""
        DO $$ BEGIN
          IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '{ROLE}') THEN
            CREATE ROLE {ROLE} NOLOGIN;
          END IF;
        END $$
        """
    )
    op.execute(f"CREATE SCHEMA IF NOT EXISTS {SCHEMA}")
    for name, query in VIEWS.items():
        op.execute(
            f"CREATE OR REPLACE VIEW {SCHEMA}.{name}"
            f" WITH (security_barrier = true, security_invoker = false) AS {query}"
        )
    op.execute(f"GRANT USAGE ON SCHEMA {SCHEMA} TO {ROLE}")
    op.execute(f"GRANT SELECT ON {', '.join(f'{SCHEMA}.{name}' for name in VIEWS)} TO {ROLE}")


def downgrade() -> None:
    """Drop the views, the schema and the role. A member login stays, with no rights left."""
    op.execute("SET LOCAL lock_timeout = '5s'")
    for name in reversed(VIEWS):
        op.execute(f"DROP VIEW IF EXISTS {SCHEMA}.{name}")
    op.execute(f"REVOKE ALL ON SCHEMA {SCHEMA} FROM {ROLE}")
    op.execute(f"DROP SCHEMA {SCHEMA}")
    op.execute(f"DROP ROLE {ROLE}")
