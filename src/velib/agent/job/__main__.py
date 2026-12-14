"""Command: run one hour of the agent job. `python -m velib.agent.job [--clock T] [--replay LABEL]`.

With no arguments it is the live hourly job: the clock is the last whole hour
(UTC), it waits for the forecast until 25 past, and it stops agent runs at 35
past. `--replay LABEL` works a past clock out again as a labelled replay: it
looks for the forecast once, has no stop, and never touches the live answers.
"""

import argparse
import asyncio
import datetime
import sys

import sqlalchemy.ext.asyncio

from velib import db
from velib.agent import tables
from velib.agent.job import settings as settings_file
from velib.agent.job.run import RunSet, Tools, last_whole_hour, run_hour
from velib.agent.review import model, search, sql
from velib.agent.review.config import get_review_settings
from velib.config import DatabaseSettings
from velib.logs import configure_logging

# The LLM's SQL reads only the clock-cut views, live and in a replay alike.
LLM_SCHEMAS = ("asof",)


def _clock(text: str) -> datetime.datetime:
    """A whole UTC hour, such as 2026-12-01T13:00Z."""
    moment = datetime.datetime.fromisoformat(text)
    if moment.tzinfo is None:
        raise argparse.ArgumentTypeError("give the clock with its time zone, such as ...T13:00Z")
    moment = moment.astimezone(datetime.UTC)
    if moment != last_whole_hour(moment):
        raise argparse.ArgumentTypeError("the clock must be a whole hour")
    return moment


async def _main(clock: datetime.datetime | None, replay: str | None) -> int:
    """Wire the real model, search and database together, and run the hour."""
    now = lambda: datetime.datetime.now(datetime.UTC)
    live = replay is None
    if clock is None:
        clock = last_whole_hour(now())
    if live and clock != last_whole_hour(now()):
        sys.exit("A live run is for the current hour only; a past hour needs --replay LABEL.")
    settings = get_review_settings()
    engine = db.make_engine(DatabaseSettings().database_url)
    query_engine = sql.make_query_engine(settings.llm_database_url.get_secret_value())
    exa = search.make_exa_client(settings.exa_api_key)
    mistral = model.make_mistral_client(settings.mistral_api_key)
    try:
        summary = await run_hour(
            clock,
            stations=settings_file.development_stations(),
            sessions=sqlalchemy.ext.asyncio.async_sessionmaker(engine, expire_on_commit=False),
            tools=Tools(
                model=model.MistralChatModel(mistral),
                queries=sql.QueryRunner(query_engine, LLM_SCHEMAS),
                # A replay never sees a page published after its clock.
                search_for=lambda at: search.ExaSearch(exa, None if live else at),
            ),
            run_set=RunSet(
                tables.RunKind.LIVE if live else tables.RunKind.REPLAY, None if live else replay
            ),
            now=now,
            wait=live,
        )
    finally:
        await exa.aclose()
        await query_engine.dispose()
        await engine.dispose()
    # A missed hour is saved and is not a crash: Kubernetes must not retry it.
    del summary
    return 0


def main() -> None:
    """Parse the arguments and run one hour."""
    parser = argparse.ArgumentParser(description="Run one hour of the agent job.")
    parser.add_argument("--clock", type=_clock, help="the clock t, a whole UTC hour")
    parser.add_argument("--replay", metavar="LABEL", help="run a past clock as this replay set")
    arguments = parser.parse_args()
    configure_logging("INFO")
    sys.exit(asyncio.run(_main(arguments.clock, arguments.replay)))


if __name__ == "__main__":
    main()
