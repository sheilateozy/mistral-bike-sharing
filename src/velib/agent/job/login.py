"""The start-up check on the login the LLM's SQL runs under.

The hourly job's LLM must never be able to tell a live run from a replay, nor read
past its clock, so its SQL runs as `llm_station`, a member of `llm_asof_station_ro`
only. That role reads exactly the station agent's asof views, which include every
table its `query_data` text describes. The check is an allow-list: the relations the login can read, in every
schema but PostgreSQL's own, must be exactly `ALLOWED`, and it must have no access
to schema `agent`, which holds the raw, uncut tables. Any other login, wider or
narrower, stops the job before any agent runs.
"""

import asyncio
from typing import Final

import sqlalchemy
import sqlalchemy.ext.asyncio

from velib.agent.review import sql

# The station agent's asof views, and nothing else:
# what revision c71e4d9a2b58 granted the role, less `forecast_scores` (4e7b65011bee).
ALLOWED: Final = frozenset(
    f"asof.{name}"
    for name in (
        "station_hourly",
        "station_hourly_model",
        "network_hourly",
        "station_neighbours_hourly",
        "station_neighbours",
        "calendar_hourly",
        "weather_actuals_hourly",
        "weather_forecasts_hourly",
        "station_weather_point",
        "stations",
        "flows_15min",
        "station_status_15min",
        "forecast_runs",
        "forecasts",
        "needs",
        "anomalies",
        "decisions",
    )
)
# How long the check may take, the connection included.
CHECK_SECONDS: Final = 60
# The schema of the raw, uncut tables: the login may not even look inside it.
REFUSED_SCHEMA: Final = "agent"
# The schema `ALLOWED` lives in: the login must be able to use it.
NEEDED_SCHEMA: Final = "asof"
# Schemas PostgreSQL itself keeps, which every login may read: left out of the check.
_SYSTEM_SCHEMAS: Final = ("information_schema",)
_SYSTEM_PREFIX: Final = "pg\\_%"
# Tables, views, materialised views, partitioned and foreign tables: what FROM can read.
_READ_KINDS: Final = ("r", "v", "m", "p", "f")

_NAMESPACES = sql.CATALOG_NAMESPACES
_RELATIONS = sql.CATALOG_RELATIONS


def _readable() -> sqlalchemy.Select[str, str]:
    """Every relation outside PostgreSQL's own schemas that the login may read, even one column of."""
    return (
        sqlalchemy.select(_NAMESPACES.c.nspname, _RELATIONS.c.relname)
        .select_from(_RELATIONS.join(_NAMESPACES, _NAMESPACES.c.oid == _RELATIONS.c.relnamespace))
        .where(
            _NAMESPACES.c.nspname.not_in(_SYSTEM_SCHEMAS),
            _NAMESPACES.c.nspname.not_like(_SYSTEM_PREFIX),
            _RELATIONS.c.relkind.in_(_READ_KINDS),
            sqlalchemy.func.has_any_column_privilege(_RELATIONS.c.oid, "SELECT"),
        )
    )


def _uses(schema: str) -> sqlalchemy.Select[bool]:
    """Whether the login may use `schema`."""
    return sqlalchemy.select(sqlalchemy.func.has_schema_privilege(schema, "USAGE"))


class QueryLoginTooWide(RuntimeError):
    """The LLM's login can read other than exactly what the station agent may."""


async def check_query_login(engine: sqlalchemy.ext.asyncio.AsyncEngine) -> None:
    """Raise `QueryLoginTooWide` unless the login reads exactly `ALLOWED` here.

    Asks the database about the login's own rights; reads no rows.
    """
    # A hung database fails the hour here, at once, not at the CronJob's deadline.
    async with asyncio.timeout(CHECK_SECONDS), engine.connect() as connection:
        readable = {
            f"{schema}.{name}" for schema, name in (await connection.execute(_readable())).all()
        }
        uses_refused = bool(await connection.scalar(_uses(REFUSED_SCHEMA)))
        uses_needed = bool(await connection.scalar(_uses(NEEDED_SCHEMA)))
    extra, missing = sorted(readable - ALLOWED), sorted(ALLOWED - readable)
    if extra or missing or uses_refused or not uses_needed:
        # Names of database objects only: no address, no login name, no password.
        raise QueryLoginTooWide(
            f"the LLM's database login can also read {extra}, can't read {missing},"
            f" uses schema {REFUSED_SCHEMA}: {uses_refused},"
            f" uses schema {NEEDED_SCHEMA}: {uses_needed}."
            " It must be llm_station (role llm_asof_station_ro)."
        )
