"""Command: score every saved decision of one replay label. `python -m velib.agent.evals --label L --out DIR`.

Reads the database named by DATABASE_URL and writes nothing to it. The results go
to DIR: decisions.csv, averages.csv, whole_day.csv, summary.json and report.md.
"""

import argparse
import asyncio
import pathlib
from collections.abc import Sequence

import structlog

from velib import db
from velib.agent.evals.score import score_label
from velib.agent.job.settings import development_stations
from velib.config import DatabaseSettings
from velib.logs import configure_logging

log = structlog.get_logger()


async def _main(label: str, out_dir: pathlib.Path) -> None:
    """Score the label on the database the settings name."""
    engine = db.make_engine(DatabaseSettings().database_url)
    try:
        summary = await score_label(
            db.make_session_factory(engine),
            label=label,
            out_dir=out_dir,
            stations=development_stations(),
        )
    finally:
        await engine.dispose()
    log.info(
        "move_eval_written",
        label=label,
        out_dir=str(out_dir),
        decisions={
            period: summary[period]["decisions"]
            for period in ("dev", "held_out", "after")
            if period in summary
        },
    )


def main(argv: Sequence[str] | None = None) -> None:
    """Parse the arguments and score the label."""
    parser = argparse.ArgumentParser(description="Score the saved move decisions of one label.")
    parser.add_argument("--label", required=True, help="the replay label, such as trace-read-a")
    parser.add_argument("--out", required=True, type=pathlib.Path, help="folder for the results")
    arguments = parser.parse_args(argv)
    configure_logging("INFO")
    asyncio.run(_main(arguments.label, arguments.out))


if __name__ == "__main__":
    main()
