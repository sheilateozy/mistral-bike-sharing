"""The start-up check on the login the LLM's SQL runs under.

The hourly job's LLM must never be able to tell a live run from a replay, so its
SQL runs as `llm_station`, a member of `llm_asof_station_ro` only: that role reads
the asof views the station agent's maps describe and not the nightly plan views,
which show the run set. If the job is started with a wider login by mistake (the
old cronjob's `llm_replay`, or the live `llm`), it stops before any agent runs,
rather than quietly giving the LLM more than it may see.
"""

from typing import Final

import sqlalchemy
import sqlalchemy.ext.asyncio

# Views the station agent may never read: nightly replays need them with their run set.
REFUSED: Final = ("asof.plans", "asof.plan_curves", "asof.plan_scores")
# A view it must read: without it the login is not the station agent's at all.
NEEDED: Final = "asof.needs"
# Schemas holding the raw, uncut tables.
REFUSED_SCHEMAS: Final = ("agent",)


# The catalog, which every login may read: naming a view as 'asof.plans'::regclass
# would need USAGE on asof, which a wrong login may lack, so its oid is looked up.
_NAMESPACES = sqlalchemy.table(
    "pg_namespace", sqlalchemy.column("oid"), sqlalchemy.column("nspname"), schema="pg_catalog"
)
_RELATIONS = sqlalchemy.table(
    "pg_class",
    sqlalchemy.column("oid"),
    sqlalchemy.column("relname"),
    sqlalchemy.column("relnamespace"),
    schema="pg_catalog",
)


def _can_read(name: str) -> sqlalchemy.Select[tuple[bool]]:
    """Whether the login may SELECT from `name` (schema.view); false if there is none."""
    schema, relation = name.split(".")
    return (
        sqlalchemy.select(
            sqlalchemy.func.coalesce(
                sqlalchemy.func.bool_or(
                    sqlalchemy.func.has_table_privilege(_RELATIONS.c.oid, "SELECT")
                ),
                sqlalchemy.false(),
            )
        )
        .select_from(_RELATIONS.join(_NAMESPACES, _NAMESPACES.c.oid == _RELATIONS.c.relnamespace))
        .where(_NAMESPACES.c.nspname == schema, _RELATIONS.c.relname == relation)
    )


def _uses(schema: str) -> sqlalchemy.Select[tuple[bool]]:
    """Whether the login may use `schema`."""
    return sqlalchemy.select(sqlalchemy.func.has_schema_privilege(schema, "USAGE"))


class QueryLoginTooWide(RuntimeError):
    """The LLM's login can read more than the station agent may, or not what it needs."""


async def check_query_login(engine: sqlalchemy.ext.asyncio.AsyncEngine) -> None:
    """Raise `QueryLoginTooWide` unless the login has exactly the station agent's reach here.

    Asks the database about the login's own rights; reads no rows.
    """
    async with engine.connect() as connection:
        refused = [name for name in REFUSED if await connection.scalar(_can_read(name))]
        refused += [name for name in REFUSED_SCHEMAS if await connection.scalar(_uses(name))]
        needed = await connection.scalar(_uses("asof")) and await connection.scalar(
            _can_read(NEEDED)
        )
    if refused or not needed:
        # Names of database objects only: no address, no login name, no password.
        raise QueryLoginTooWide(
            f"the LLM's database login can read {refused} and needed {NEEDED}: {bool(needed)}."
            " It must be llm_station (role llm_asof_station_ro)."
        )
