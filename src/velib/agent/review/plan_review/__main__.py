"""Command: review one plan run. `python -m velib.agent.review.plan_review <plan_run_id>`."""

import argparse
import asyncio
import datetime
import sys
import uuid

import sqlalchemy

from velib import db
from velib.agent import tables
from velib.agent.review import model, search, sql
from velib.agent.review.config import get_review_settings
from velib.agent.review.plan_review.run import review_plan_run
from velib.config import DatabaseSettings
from velib.logs import configure_logging


async def _main(plan_run_id: uuid.UUID) -> None:
    """Wire the real model, search and database together, and review the plan run."""
    settings = get_review_settings()
    engine = db.make_engine(DatabaseSettings().database_url)
    query_engine = sql.make_query_engine(settings.llm_database_url.get_secret_value())
    exa = search.make_exa_client(settings.exa_api_key)
    try:
        async with engine.connect() as connection:
            kinds = set(
                await connection.scalars(
                    sqlalchemy.select(tables.Plan.run_kind).where(
                        tables.Plan.plan_run_id == plan_run_id
                    )
                )
            )
        if kinds - {tables.RunKind.LIVE}:
            # The tools below read the present, which a replayed night must not see.
            sys.exit("This command reviews live plan runs only.")
        await review_plan_run(
            plan_run_id,
            engine=engine,
            model=model.MistralChatModel(model.make_mistral_client(settings.mistral_api_key)),
            # A live run reads the present: the hourly tables and the agent's own.
            queries=sql.QueryRunner(query_engine, ("public", tables.SCHEMA)),
            search=search.ExaSearch(exa),
            clock=lambda: datetime.datetime.now(datetime.UTC),
        )
    finally:
        await exa.aclose()
        await query_engine.dispose()
        await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Review every pending station of one plan run.")
    parser.add_argument("plan_run_id", type=uuid.UUID)
    configure_logging("INFO")
    asyncio.run(_main(parser.parse_args().plan_run_id))
