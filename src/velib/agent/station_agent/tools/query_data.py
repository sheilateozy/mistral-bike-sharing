"""The agent's way to the database: every query is checked, given the run's clock, then run."""

import datetime
from typing import Any, Final

from velib.agent.station_agent.tools import check_sql
from velib.agent.station_agent.tools.run_sql import QueryFailed, QueryResult, QueryRunner

# The most rows one query may give the agent. Past it, a result could fill the job's memory
# and the model's context. The largest saved in the development runs had 189 rows.
MAX_ROWS: Final = 1_000


class ClockedQueries:
    """Runs the agent's queries for one run, whose "now" is one fixed moment.

    Backend code sets the clock when it makes this object: the plan's run time,
    live and in a replay alike. The agent can't change it, and a query can only
    reach the database through `prepare`.
    """

    def __init__(self, runner: QueryRunner, clock: datetime.datetime) -> None:
        """`clock` is the moment every query of this run calls "now"; it needs a time zone."""
        if clock.tzinfo is None:
            raise ValueError("the clock needs a time zone, or the run's time could move")
        self._runner = runner
        self._clock = clock

    def prepare(self, query: str) -> check_sql.Prepared:
        """The agent's `query` as it may run; raises `check_sql.Refused` if it may not."""
        return check_sql.prepare(query, self._clock)

    async def run(self, prepared: check_sql.Prepared) -> QueryResult:
        """The rows of a prepared query; raises `QueryFailed` with a text for the agent.

        Every relation the query names must be one the runner's login may read in
        the runner's own schemas, or the query is refused before it is sent. A query
        with more than `MAX_ROWS` rows fails and shows none: a part could pass for the whole.
        """
        readable = await self._runner.readable()
        for schema, name in prepared.relations:
            if not readable.allows(schema, name, prepared.ctes):
                written = name if schema is None else f"{schema}.{name}"
                raise check_sql.Refused(check_sql.NOT_IN_MAP.format(what=written))
        # One row more than allowed, to tell a full answer from a longer one.
        answer = await self._runner.run(
            check_sql.at_most(prepared.sql, MAX_ROWS + 1), as_of=self._clock
        )
        if len(answer.rows) > MAX_ROWS:
            raise QueryFailed(
                f"This query returns more than {MAX_ROWS:,} rows, so none are shown. "
                "Ask for sums and counts, or add a LIMIT."
            )
        return answer

    def about(self, prepared: check_sql.Prepared) -> dict[str, Any]:
        """What to tell the agent, and to save, when its query was not run as written.

        The words never hint that the time could be anything but the time now: the
        agent must not be able to tell a live run from a replayed hour.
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
