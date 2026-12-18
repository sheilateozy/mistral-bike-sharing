"""Command: run one hour of the agent job. `python -m velib.agent.job [--clock T] [--replay LABEL]`.

With no arguments it is the live hourly job: the clock is the last whole hour
(UTC), it waits for the forecast until 25 past, and it stops agent runs at 35
past. `--replay LABEL` works a past clock out again as a labelled replay: it
looks for the forecast once, has no stop, and never touches the live answers.
A live run is for the current hour only, so a missed live hour is never filled in.
"""

import argparse
import asyncio
import contextlib
import dataclasses
import datetime
import sys
from collections.abc import AsyncGenerator, Callable, Sequence
from typing import Final

import sqlalchemy.ext.asyncio

from velib.agent import tables
from velib.agent.job.gather_facts import history
from velib.agent.job.run_hour import RunSet, Sessions, Tools, log_failure, run_hour
from velib.agent.job.setup import check_login
from velib.agent.job.setup import settings as settings_file
from velib.agent.station_agent import llm
from velib.agent.station_agent.config import get_review_settings
from velib.agent.station_agent.tools import run_sql, web_search
from velib.evals.judges import run_judges as judges
from velib.evals.judges.ask_claude import make_asker
from velib.shared import database
from velib.shared.config import DatabaseSettings
from velib.shared.logs import configure_logging

# The agent's SQL reads only the clock-cut views, live and in a replay alike.
LLM_SCHEMAS = ("asof",)


class NotThisHour(ValueError):
    """A live run asked for an hour that isn't the current one."""


@dataclasses.dataclass(frozen=True)
class Plan:
    """What one command line asks for: the clock, the run set, and the web search's cutoff."""

    clock: datetime.datetime
    run_set: RunSet
    # Pages published after this are dropped: the clock in a replay, none live.
    published_before: datetime.datetime | None

    @property
    def live(self) -> bool:
        """Whether this is the live hourly job."""
        return self.run_set.live


def plan(clock: datetime.datetime | None, replay: str | None, now: datetime.datetime) -> Plan:
    """The run a command line asks for at wall-clock `now`.

    Raises `NotThisHour` for a live run of any hour but the current one.
    """
    current = history.last_hour_end(now)
    if replay is None:
        if clock not in (None, current):
            raise NotThisHour(
                "A live run is for the current hour only; a past hour needs --replay LABEL."
            )
        return Plan(current, RunSet(tables.RunKind.LIVE, None), published_before=None)
    if clock is None:
        raise NotThisHour("A replay needs --clock.")
    return Plan(clock, RunSet(tables.RunKind.REPLAY, replay), published_before=clock)


def _clock(text: str) -> datetime.datetime:
    """A whole UTC hour, such as 2026-12-01T13:00Z."""
    moment = datetime.datetime.fromisoformat(text)
    if moment.tzinfo is None:
        raise argparse.ArgumentTypeError("give the clock with its time zone, such as ...T13:00Z")
    moment = moment.astimezone(datetime.UTC)
    if moment != history.last_hour_end(moment):
        raise argparse.ArgumentTypeError("the clock must be a whole hour")
    return moment


def _now() -> datetime.datetime:
    """The wall clock, in UTC."""
    return datetime.datetime.now(datetime.UTC)


# How long a past hour waits for a free database connection: hours run side by side share four.
REPLAY_WAIT_SECONDS: Final = 600


@dataclasses.dataclass(frozen=True)
class Opened:
    """What an hour runs on: the stations, the database, and the agent's tools."""

    stations: Sequence[int]
    sessions: Sessions
    tools: Tools


@contextlib.asynccontextmanager
async def open_tools(
    published_before: Callable[[datetime.datetime], datetime.datetime | None], *, live: bool
) -> AsyncGenerator[Opened]:
    """Open the real model, search and database, and close them at the end.

    `published_before` gives the web search's cutoff for an hour's clock. Every hour run
    on one `Opened` shares its one query runner, so its cap on queries at once holds
    for all of them together.
    """
    async with contextlib.AsyncExitStack() as cleanup:
        review_settings = get_review_settings()
        stations = await asyncio.to_thread(settings_file.development_stations)
        engine = database.make_engine(
            DatabaseSettings().database_url, wait_seconds=30 if live else REPLAY_WAIT_SECONDS
        )
        cleanup.push_async_callback(engine.dispose)
        query_engine = run_sql.make_query_engine(
            review_settings.llm_database_url.get_secret_value()
        )
        cleanup.push_async_callback(query_engine.dispose)
        # Before any run: a login that can see the run set stops the hour here.
        await check_login.check_query_login(query_engine)
        exa = web_search.make_exa_client(review_settings.exa_api_key)
        cleanup.push_async_callback(exa.aclose)
        mistral = llm.make_mistral_client(review_settings.mistral_api_key)
        sessions = sqlalchemy.ext.asyncio.async_sessionmaker(engine, expire_on_commit=False)
        yield Opened(
            stations=stations,
            sessions=sessions,
            tools=Tools(
                model=llm.MistralChatModel(mistral),
                queries=run_sql.QueryRunner(query_engine, LLM_SCHEMAS),
                search_for=lambda clock: web_search.ExaSearch(exa, published_before(clock)),
                # Live runs are judged as each answer is saved; replays by command.
                judge_run=judges.live_hook(sessions, make_asker) if live else None,
            ),
        )


async def _main(asked: Plan) -> int:
    """Wire the real model, search and database together, and run the hour.

    A missed hour is saved and is not a failure: Kubernetes must not retry it.
    Any failure, while wiring up too, is logged by its kind only: the text of a
    settings or database error can hold an address or a key.
    """
    try:
        async with open_tools(lambda _clock: asked.published_before, live=asked.live) as opened:
            await run_hour(
                asked.clock,
                stations=opened.stations,
                sessions=opened.sessions,
                tools=opened.tools,
                run_set=asked.run_set,
                now=_now,
                wait=asked.live,
            )
    except Exception as error:  # noqa: BLE001 - logged without its text, which can hold the database's address
        log_failure("agent_hour_failed", error, clock=asked.clock.isoformat())
        return 1
    return 0


def main() -> None:
    """Parse the arguments and run one hour."""
    parser = argparse.ArgumentParser(description="Run one hour of the agent job.")
    parser.add_argument("--clock", type=_clock, help="the clock t, a whole UTC hour")
    parser.add_argument("--replay", metavar="LABEL", help="run a past clock as this replay set")
    arguments = parser.parse_args()
    configure_logging("INFO")
    try:
        asked = plan(arguments.clock, arguments.replay, _now())
    except NotThisHour as refused:
        parser.error(str(refused))
    sys.exit(asyncio.run(_main(asked)))


if __name__ == "__main__":
    main()
