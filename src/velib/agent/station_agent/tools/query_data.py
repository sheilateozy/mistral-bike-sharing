"""The LLM's way to the database: every query is checked, given the run's clock, then run."""

import datetime
from typing import Any

from velib.agent.station_agent.tools import check_sql
from velib.agent.station_agent.tools.run_sql import QueryResult, QueryRunner


class ClockedQueries:
    """Runs the LLM's queries for one run, whose "now" is one fixed moment.

    Backend code sets the clock when it makes this object: the plan's run time,
    live and in a replay alike. The LLM can't change it, and a query can only
    reach the database through `prepare`.
    """

    def __init__(self, runner: QueryRunner, clock: datetime.datetime) -> None:
        """`clock` is the moment every query of this run calls "now"; it needs a time zone."""
        if clock.tzinfo is None:
            raise ValueError("the clock needs a time zone, or the run's time could move")
        self._runner = runner
        self._clock = clock

    def prepare(self, query: str) -> check_sql.Prepared:
        """The LLM's `query` as it may run; raises `check_sql.Refused` if it may not."""
        return check_sql.prepare(query, self._clock)

    async def run(self, prepared: check_sql.Prepared) -> QueryResult:
        """The rows of a prepared query; raises `QueryFailed` with a text for the LLM.

        Every relation the query names must be one the runner's login may read in
        the runner's own schemas, or the query is refused before it is sent.
        """
        readable = await self._runner.readable()
        for schema, name in prepared.relations:
            if not readable.allows(schema, name, prepared.ctes):
                written = name if schema is None else f"{schema}.{name}"
                raise check_sql.Refused(check_sql.NOT_IN_MAP.format(what=written))
        return await self._runner.run(prepared.sql, as_of=self._clock)

    def about(self, prepared: check_sql.Prepared) -> dict[str, Any]:
        """What to tell the LLM, and to save, when its query was not run as written.

        The words never hint that the time could be anything but the time now: the
        LLM must not be able to tell a live run from a replayed hour.
        """
        if not prepared.replaced:
            return {}
        stamp = check_sql.stamp(self._clock)
        return {
            "note": (
                f"now() and current_date give the time now, {stamp}. Your query ran with "
                f"{', '.join(prepared.replaced)} written as that time, as query_as_run shows."
            ),
            "query_as_run": prepared.sql,
        }
