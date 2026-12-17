"""remove what only the nightly design used: its tables, views, roles, columns and rows

The first design ran one agent each night and wrote a plan for the next day. The
hourly job replaced it, so what only the nightly agent used goes:

- the plan tables `agent.plans`, `agent.plan_curves`, `agent.plan_scores`, and
  their views in schema `asof`;
- `agent.forecast_scores` and its `asof` view: only the nightly scoring wrote it,
  yet the hourly agent's role could read it;
- the roles `llm_ro` and `llm_asof_ro`. `llm_ro` also held a default privilege in
  schema `agent`, which would have let it read every new table there;
- on `agent.agent_runs`: `plan_run_id` with its link and its check, and the
  columns `decision`, `move` and `reason` with their check. `agent.decisions`
  holds the move, and nothing reads these. The tasks `plan_review` and
  `anomaly_triage` go too, with the default that named `plan_review`: a run
  always names its task;
- the forecast source `baseline`, and every forecast run the nightly agent made:
  `baseline` runs, and Timestral runs made at the night's 01:30 Paris, the only
  ones whose clock is not on the hour. Their forecasts go first;
- `public.station_facts`, which only the nightly review read.

Rows of the old tasks are deleted with their tool calls before the column and
the check change. A row this deletes does not come back on the way down.

Roles belong to the whole server, not to one database. On a server whose other
database still grants one of the two roles something, this revision takes the
role's rights in this database away and leaves the role for that database's own
upgrade to drop (it says so in a NOTICE). Live has one database, so the roles go
there at once. Revoking needs the login that granted: the one that runs every
migration. The two logins that were members (`llm`, `llm_replay`) stay, with no
role, until they are deleted (see the go-live order below).

Known gaps, left on purpose:
- The role guard skips rows of pg_shdepend with dbid 0: rights on objects of
  the whole server, such as `GRANT CONNECT ON DATABASE other TO llm_ro`. With
  such a grant, DROP ROLE fails and the whole revision rolls back. Nothing in
  this repo makes one, and live has none.
- The job's start-up check (velib/agent/job/setup/login.py) doesn't look at
  sequences. Live has one, `public.backfill_log_id_seq`, and nothing grants it
  to the query role.

Every statement can run again over itself. Going back makes every table, view,
column, check, role and grant again as revision c71e4d9a2b58 left them, but
empty: the deleted rows are gone, and the two roles have no member.

Filling `public.station_facts` again after going back: its rows came from the
history backfill's reference step, whose area code was removed with this
revision. Check out commit c884e2f, the one before it, and from there run
`python -m velib.backfill reference-fetch --folder F`, then
`python -m velib.backfill reference-load --folder F --first D1 --last D2`, on the
database at c71e4d9a2b58. That step adds only missing rows, so running it again
is safe. On live it held 1,525 rows, one per station.

Go-live order on live, each step only after the one before it worked and each
with the owner's typed go:

1. This revision on live, with the hourly job's tables and the station role
   (c71e4d9a2b58), as one reviewed step: every revision live lacks, in one
   migration run. Its DROP ROLE also ends the two logins' memberships. Run
   it from 52 past the hour to 5 past the next. Both the hourly forecast
   (deploy/forecast-hourly) and the agent job (deploy/agent-job) are due at 8
   past (UTC). On time, each is stopped at 36 past. A late start may still
   begin up to 5 minutes late for the forecast and up to 15 for the agent job,
   and Kubernetes counts their 28 minutes from that start: the forecast may
   then write up to 41 past and the agent job run up to 51 past. The agent job
   matters too: its rows point at `forecast_runs`, so it waits on the locks
   below. The forecast usually writes `forecast_runs` and `forecasts` at about
   10 to 12 past (27 live runs, up to 16 Dec). Run it with a lock timeout of 5 seconds set
   from outside as well (`PGOPTIONS='-c lock_timeout=5s'`, or on the runner's
   connection). The revision's first statement sets the same timeout for its
   own transaction. Then a lock it can't get within 5 seconds fails the whole
   revision, which can simply run again, instead of queueing behind the
   forecast's write and holding up the writes behind it.
   The whole revision is one transaction, so every lock below is held until it
   commits. On the scratch `backfill` database (593 runs, 1,120,770 forecasts;
   live had 91 and 173,880) the whole upgrade took 1.7 seconds, start-up
   included. Its statements that touch `forecast_runs` or `forecasts`, with the
   lock each takes (measured with pg_locks on PostgreSQL 17):
   - dropping `agent.plans` and `agent.forecast_scores`: ACCESS EXCLUSIVE on
     `forecast_runs`, because each holds a foreign key to it. This blocks the
     forecast's reads and writes until the commit;
   - `DELETE FROM agent.forecasts` and `DELETE FROM agent.forecast_runs` (the
     nightly and baseline rows; 0 rows on live): ROW EXCLUSIVE, which blocks
     neither reads nor inserts. Each still reads its whole table;
   - replacing the source check on `forecast_runs` and on `forecasts`: ACCESS
     EXCLUSIVE on each table, held while the new check reads every row.
2. Right after step 1, and before any other Terraform apply (while Terraform
   lists `llm` and `llm_replay` with their dropped roles in `database_roles`,
   any apply would try to grant those roles again and fail): the reviewed
   Terraform change that takes `llm` and `llm_replay` out of `password_logins`
   in infra/logins.tf and adds `llm_station`, whose role step 1 made. Apply a
   saved plan, read whole first. List for the owner by name everything it
   destroys or changes: the two `google_sql_user` entries, which are
   forgotten, not deleted, because of `deletion_policy = "ABANDON"` (check it
   is in the state too, not only in the code), and everything else keyed on
   `password_logins` (Secret Manager secrets and versions, and any IAM binding
   on them). If the plan touches anything outside those three logins, stop.
3. scripts/logins/check_logins.sh, whose catalog check proves that `llm` and
   `llm_replay` hold no role and no right in schemas agent, asof and public,
   then scripts/logins/limit_login_connections.py for the agent, llm_station and web logins.
4. In the same session, right after step 3: delete the two abandoned logins
   from the instance (`gcloud sql users delete`) and remove any secret of theirs
   that is left. A login with a working password that nothing manages is not
   left on the database, even with no role.

Revision ID: 4e7b65011bee
Revises: c71e4d9a2b58
Create Date: 2026-12-16 18:00:00.000000
"""

from collections.abc import Sequence

import alembic.op as op

# ruff: noqa: S608 - every statement is built from the fixed names and queries in this file

# Revision identifiers, used by Alembic.
revision: str = "4e7b65011bee"
down_revision: str | Sequence[str] | None = "c71e4d9a2b58"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ASOF = "asof"
REPLAY_ROLE = "llm_asof_ro"
NIGHTLY_ROLE = "llm_ro"
STATION_ROLE = "llm_asof_station_ro"
PLAN_VIEWS = ("plans", "plan_curves", "plan_scores")
# The run's clock, as the views read it. Without the missing-ok flag, an unset clock raises.
CLOCK = "current_setting('velib.as_of')::timestamptz"
# A forecast run the nightly agent made: a baseline, or a run whose clock is not on the hour.
NIGHTLY_RUN = "source <> 'timestral' OR as_of <> date_trunc('hour', as_of, 'UTC')"
# What the nightly role read in schema public: revision 5d48d6a6f74e's list.
NIGHTLY_READS = (
    "station_hourly",
    "station_hourly_model",
    "network_hourly",
    "station_neighbours_hourly",
    "calendar_hourly",
    "weather_actuals_hourly",
    "weather_forecasts_hourly",
    "station_weather_point",
    "stations",
    "flows_15min",
    "station_status_15min",
    "station_neighbours",
)
SOURCE_CHECKS = {
    "forecast_runs": "ck_forecast_runs_source_known",
    "forecasts": "ck_forecasts_source_known",
}
TASK_CHECK = "ck_agent_runs_task_known"


def _drop_role(role: str, revokes: Sequence[str]) -> str:
    """A block that runs `revokes`, then drops `role` unless another database still needs it."""
    statements = "\n    ".join(f"{revoke};" for revoke in revokes)
    return f"""
DO $$ BEGIN
  IF EXISTS (SELECT FROM pg_roles WHERE rolname = '{role}') THEN
    {statements}
    IF EXISTS (
      SELECT FROM pg_shdepend
      WHERE refclassid = 'pg_authid'::regclass
        AND refobjid = (SELECT oid FROM pg_roles WHERE rolname = '{role}')
        AND dbid NOT IN (0, (SELECT oid FROM pg_database WHERE datname = current_database()))
    ) THEN
      RAISE NOTICE 'role {role} keeps rights in another database: left for its upgrade to drop';
    ELSE
      DROP ROLE {role};
    END IF;
  END IF;
END $$
"""


def _create_role(role: str) -> str:
    """A block that makes `role`, a group that can't log in, unless it is there already."""
    return f"""
DO $$ BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '{role}') THEN
    CREATE ROLE {role} NOLOGIN;
  END IF;
END $$
"""


def upgrade() -> None:
    """Drop the nightly design's views, roles, rows, columns and tables, in that order."""
    # Each statement locks only the table or view it names; the collector's tables are
    # not touched. If a reader holds one of them, give up after 5 seconds.
    op.execute("SET LOCAL lock_timeout = '5s'")
    for name in reversed(PLAN_VIEWS):
        op.execute(f"DROP VIEW IF EXISTS {ASOF}.{name}")
    op.execute(
        _drop_role(
            REPLAY_ROLE,
            (
                f"REVOKE ALL ON ALL TABLES IN SCHEMA {ASOF} FROM {REPLAY_ROLE}",
                f"REVOKE ALL ON SCHEMA {ASOF} FROM {REPLAY_ROLE}",
            ),
        )
    )
    op.execute(
        _drop_role(
            NIGHTLY_ROLE,
            (
                f"ALTER DEFAULT PRIVILEGES IN SCHEMA agent REVOKE ALL ON TABLES FROM {NIGHTLY_ROLE}",
                f"REVOKE ALL ON ALL TABLES IN SCHEMA public, agent FROM {NIGHTLY_ROLE}",
                f"REVOKE ALL ON SCHEMA public, agent FROM {NIGHTLY_ROLE}",
            ),
        )
    )

    op.execute(
        "DELETE FROM agent.tool_calls WHERE agent_run_id IN"
        " (SELECT agent_run_id FROM agent.agent_runs WHERE task <> 'station')"
    )
    op.execute("DELETE FROM agent.agent_runs WHERE task <> 'station'")
    op.execute(
        "ALTER TABLE agent.agent_runs"
        " DROP CONSTRAINT IF EXISTS ck_agent_runs_plan_review_has_a_plan,"
        " DROP CONSTRAINT IF EXISTS fk_agent_runs_plan_run_id_plans,"
        " DROP CONSTRAINT IF EXISTS ck_agent_runs_decision_known,"
        f" DROP CONSTRAINT IF EXISTS {TASK_CHECK},"
        " DROP COLUMN IF EXISTS plan_run_id,"
        " DROP COLUMN IF EXISTS decision,"
        " DROP COLUMN IF EXISTS move,"
        " DROP COLUMN IF EXISTS reason,"
        " ALTER COLUMN task DROP DEFAULT,"
        f" ADD CONSTRAINT {TASK_CHECK} CHECK (task IN ('station'))"
    )

    for name in reversed(PLAN_VIEWS):
        op.execute(f"DROP TABLE IF EXISTS agent.{name}")

    op.execute(f"DROP VIEW IF EXISTS {ASOF}.forecast_scores")
    op.execute("DROP TABLE IF EXISTS agent.forecast_scores")
    nightly_runs = f"SELECT forecast_run_id FROM agent.forecast_runs WHERE {NIGHTLY_RUN}"
    op.execute(f"DELETE FROM agent.forecasts WHERE forecast_run_id IN ({nightly_runs})")
    op.execute(f"DELETE FROM agent.forecast_runs WHERE {NIGHTLY_RUN}")
    for table, check in SOURCE_CHECKS.items():
        op.execute(
            f"ALTER TABLE agent.{table} DROP CONSTRAINT IF EXISTS {check},"
            f" ADD CONSTRAINT {check} CHECK (source IN ('timestral'))"
        )
    op.execute("DROP TABLE IF EXISTS public.station_facts")


# What the downgrade makes again, as revisions 37123373bd10, 8a3eed4069b1,
# 3ef84ff0b581, 09e155908d2c and adeb005ed167 left it.
_STATION_FACTS = """
CREATE TABLE IF NOT EXISTS public.station_facts (
    station_id BIGINT NOT NULL,
    area_code VARCHAR NOT NULL,
    area_name VARCHAR NOT NULL,
    CONSTRAINT pk_station_facts PRIMARY KEY (station_id)
);
CREATE INDEX IF NOT EXISTS ix_station_facts_area_code ON public.station_facts (area_code);
GRANT SELECT ON public.station_facts TO agent_rw
"""
_FORECAST_SCORES = """
CREATE TABLE IF NOT EXISTS agent.forecast_scores (
    forecast_run_id UUID NOT NULL,
    source VARCHAR NOT NULL,
    as_of TIMESTAMP WITH TIME ZONE NOT NULL,
    run_kind VARCHAR NOT NULL,
    station_id BIGINT NOT NULL,
    target VARCHAR NOT NULL,
    target_ts TIMESTAMP WITH TIME ZONE NOT NULL,
    hours_ahead SMALLINT NOT NULL,
    actual DOUBLE PRECISION,
    middle DOUBLE PRECISION NOT NULL,
    error DOUBLE PRECISION,
    CONSTRAINT pk_forecast_scores PRIMARY KEY (forecast_run_id, station_id, target, target_ts),
    CONSTRAINT ck_forecast_scores_run_kind_known CHECK (run_kind IN ('live', 'replay')),
    CONSTRAINT ck_forecast_scores_source_known CHECK (source IN ('timestral', 'baseline')),
    CONSTRAINT ck_forecast_scores_target_known
        CHECK (target IN ('pickups', 'returns', 'bikes_available')),
    CONSTRAINT ck_forecast_scores_hours_ahead_range CHECK (hours_ahead BETWEEN 1 AND 24),
    CONSTRAINT fk_forecast_scores_forecast_run_id_forecast_runs
        FOREIGN KEY (forecast_run_id) REFERENCES agent.forecast_runs (forecast_run_id)
)
"""
_PLANS = """
CREATE TABLE IF NOT EXISTS agent.plans (
    plan_run_id UUID NOT NULL,
    station_id BIGINT NOT NULL,
    run_kind VARCHAR NOT NULL,
    label VARCHAR,
    as_of TIMESTAMP WITH TIME ZONE NOT NULL,
    plan_date DATE NOT NULL,
    forecast_run_id UUID NOT NULL,
    docks INTEGER,
    count_at_0130 INTEGER,
    station_state VARCHAR NOT NULL,
    target INTEGER,
    good_low INTEGER,
    good_high INTEGER,
    turned_away_at_count DOUBLE PRECISION,
    turned_away_at_target DOUBLE PRECISION,
    anchor_drain_more INTEGER,
    anchor_fill_more INTEGER,
    draft_move INTEGER NOT NULL,
    draft_rule VARCHAR NOT NULL,
    review VARCHAR NOT NULL,
    final_move INTEGER,
    reason TEXT,
    agent_run_id UUID,
    published_at TIMESTAMP WITH TIME ZONE,
    CONSTRAINT pk_plans PRIMARY KEY (plan_run_id, station_id),
    CONSTRAINT ck_plans_draft_rule_known
        CHECK (draft_rule IN ('move', 'in_good_range', 'shut', 'silent')),
    CONSTRAINT ck_plans_review_known
        CHECK (review IN ('pending', 'kept', 'changed', 'not_reviewed', 'not_needed')),
    CONSTRAINT ck_plans_run_kind_known CHECK (run_kind IN ('live', 'replay')),
    CONSTRAINT ck_plans_station_state_known CHECK (station_state IN ('open', 'shut', 'silent')),
    CONSTRAINT fk_plans_forecast_run_id_forecast_runs
        FOREIGN KEY (forecast_run_id) REFERENCES agent.forecast_runs (forecast_run_id)
);
CREATE TABLE IF NOT EXISTS agent.plan_curves (
    plan_run_id UUID NOT NULL,
    station_id BIGINT NOT NULL,
    start_count INTEGER NOT NULL,
    turned_away DOUBLE PRECISION NOT NULL,
    no_bike DOUBLE PRECISION NOT NULL,
    no_dock DOUBLE PRECISION NOT NULL,
    CONSTRAINT pk_plan_curves PRIMARY KEY (plan_run_id, station_id, start_count),
    CONSTRAINT ck_plan_curves_start_count_not_negative CHECK (start_count >= 0),
    CONSTRAINT fk_plan_curves_plan_run_id_plans FOREIGN KEY (plan_run_id, station_id)
        REFERENCES agent.plans (plan_run_id, station_id)
);
CREATE TABLE IF NOT EXISTS agent.plan_scores (
    plan_run_id UUID NOT NULL,
    station_id BIGINT NOT NULL,
    plan_date DATE NOT NULL,
    which VARCHAR NOT NULL,
    start_count INTEGER NOT NULL,
    turned_away DOUBLE PRECISION NOT NULL,
    no_bike DOUBLE PRECISION NOT NULL,
    no_dock DOUBLE PRECISION NOT NULL,
    CONSTRAINT pk_plan_scores PRIMARY KEY (plan_run_id, station_id, which),
    CONSTRAINT ck_plan_scores_which_known
        CHECK (which IN ('as_it_was', 'draft', 'final', 'perfect')),
    CONSTRAINT ck_plan_scores_start_count_not_negative CHECK (start_count >= 0),
    CONSTRAINT fk_plan_scores_plan_run_id_plans FOREIGN KEY (plan_run_id, station_id)
        REFERENCES agent.plans (plan_run_id, station_id)
)
"""
_AGENT_RUNS = f"""
ALTER TABLE agent.agent_runs
    ADD COLUMN IF NOT EXISTS plan_run_id UUID,
    ADD COLUMN IF NOT EXISTS decision VARCHAR,
    ADD COLUMN IF NOT EXISTS move INTEGER,
    ADD COLUMN IF NOT EXISTS reason TEXT,
    ALTER COLUMN task SET DEFAULT 'plan_review',
    DROP CONSTRAINT IF EXISTS {TASK_CHECK},
    DROP CONSTRAINT IF EXISTS ck_agent_runs_decision_known,
    DROP CONSTRAINT IF EXISTS ck_agent_runs_plan_review_has_a_plan,
    DROP CONSTRAINT IF EXISTS fk_agent_runs_plan_run_id_plans,
    ADD CONSTRAINT {TASK_CHECK} CHECK (task IN ('plan_review', 'anomaly_triage', 'station')),
    ADD CONSTRAINT ck_agent_runs_decision_known CHECK (decision IN ('keep', 'change')),
    ADD CONSTRAINT ck_agent_runs_plan_review_has_a_plan
        CHECK (task <> 'plan_review' OR plan_run_id IS NOT NULL),
    ADD CONSTRAINT fk_agent_runs_plan_run_id_plans FOREIGN KEY (plan_run_id, station_id)
        REFERENCES agent.plans (plan_run_id, station_id)
"""
_SHOWN_RUNS = f"""
SELECT DISTINCT ON (run.as_of, run.source) run.*
FROM agent.forecast_runs AS run
WHERE run.as_of <= {CLOCK}
ORDER BY run.as_of, run.source, run.status = 'ok' DESC, run.run_kind = 'live' DESC,
         run.started_at DESC, run.forecast_run_id
"""
_VIEWS = {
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
JOIN ({_SHOWN_RUNS}) AS shown
  ON shown.forecast_run_id = score.forecast_run_id AND shown.as_of = score.as_of
WHERE score.as_of <= {CLOCK} AND score.target_ts <= {CLOCK}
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


def downgrade() -> None:
    """Make the nightly design's tables, columns, checks, roles, grants and views again, empty."""
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute(_STATION_FACTS)
    for table, check in SOURCE_CHECKS.items():
        op.execute(
            f"ALTER TABLE agent.{table} DROP CONSTRAINT IF EXISTS {check},"
            f" ADD CONSTRAINT {check} CHECK (source IN ('timestral', 'baseline'))"
        )
    op.execute(_FORECAST_SCORES)
    op.execute(_PLANS)
    op.execute(_AGENT_RUNS)
    for name in ("forecast_scores", *PLAN_VIEWS):
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON agent.{name} TO agent_rw")

    op.execute(_create_role(NIGHTLY_ROLE))
    op.execute(f"GRANT USAGE ON SCHEMA public, agent TO {NIGHTLY_ROLE}")
    op.execute(f"GRANT SELECT ON {', '.join(NIGHTLY_READS)} TO {NIGHTLY_ROLE}")
    op.execute(f"GRANT SELECT ON ALL TABLES IN SCHEMA agent TO {NIGHTLY_ROLE}")
    op.execute(f"ALTER DEFAULT PRIVILEGES IN SCHEMA agent GRANT SELECT ON TABLES TO {NIGHTLY_ROLE}")

    op.execute(_create_role(REPLAY_ROLE))
    for name, query in _VIEWS.items():
        op.execute(
            f"CREATE OR REPLACE VIEW {ASOF}.{name}"
            f" WITH (security_barrier = true, security_invoker = false) AS {query}"
        )
    op.execute(f"GRANT USAGE ON SCHEMA {ASOF} TO {REPLAY_ROLE}")
    op.execute(f"GRANT SELECT ON ALL TABLES IN SCHEMA {ASOF} TO {REPLAY_ROLE}")
    op.execute(f"GRANT SELECT ON {ASOF}.forecast_scores TO {STATION_ROLE}")
