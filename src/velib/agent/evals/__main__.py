"""Command: score every saved decision of one replay label. `python -m velib.agent.evals --label L --out DIR`.

Or, with no agent at all, code's need list against the averages rung on whole Paris
days from the saved Timestral runs: `--code-days FIRST LAST` (dates, 2026-11-20).

Reads the database named by DATABASE_URL and writes nothing to it. The results go
to DIR: decisions.csv, averages.csv, whole_day.csv, all_stations.csv, summary.json
and report.md.
"""

import argparse
import asyncio
import datetime
import pathlib
import typing
from collections.abc import Sequence

import structlog

from velib import db
from velib.agent.evals import sizing
from velib.agent.evals.score import score_code_days, score_label
from velib.agent.evals.sizing import Rule as Sizing
from velib.agent.job import needs
from velib.agent.job.settings import development_stations
from velib.config import DatabaseSettings
from velib.logs import configure_logging

log = structlog.get_logger()


async def _main(
    label: str | None,
    days: Sequence[datetime.date] | None,
    order: needs.Order | None,
    rule: Sizing,
    drop_zero: bool,
    out_dir: pathlib.Path,
) -> None:
    """Score the label, or code on the days, on the database the settings name."""
    engine = db.make_engine(DatabaseSettings().database_url)
    try:
        sessions = db.make_session_factory(engine)
        if days is not None:
            summary = await score_code_days(
                sessions,
                first_day=days[0],
                last_day=days[1],
                out_dir=out_dir,
                stations=development_stations(),
                order=order,
                sizing=rule,
                drop_zero=drop_zero,
            )
        else:
            summary = await score_label(
                sessions, label=label or "", out_dir=out_dir, stations=development_stations()
            )
    finally:
        await engine.dispose()
    log.info(
        "move_eval_written",
        label=summary["label"],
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
    which = parser.add_mutually_exclusive_group(required=True)
    which.add_argument("--label", help="the replay label, such as trace-read-a")
    which.add_argument(
        "--code-days",
        nargs=2,
        type=datetime.date.fromisoformat,
        metavar=("FIRST", "LAST"),
        help="Paris days to score code against averages on, with no agent",
    )
    parser.add_argument(
        "--order",
        choices=typing.get_args(needs.Order.__value__),
        help="with --code-days: the need list's order (default: the job's setting)",
    )
    parser.add_argument(
        "--sizing",
        choices=sizing.RULES,
        default="code",
        help="with --code-days: how each move is sized (default: code's own, on the middle)",
    )
    parser.add_argument(
        "--drop-zero",
        action="store_true",
        help="with --code-days: drop needs of 0 bikes before the list is taken",
    )
    parser.add_argument("--out", required=True, type=pathlib.Path, help="folder for the results")
    arguments = parser.parse_args(argv)
    if arguments.label and (arguments.order or arguments.sizing != "code" or arguments.drop_zero):
        parser.error("--order, --sizing and --drop-zero go with --code-days, not --label")
    configure_logging("INFO")
    asyncio.run(
        _main(
            arguments.label,
            arguments.code_days,
            arguments.order,
            arguments.sizing,
            arguments.drop_zero,
            arguments.out,
        )
    )


if __name__ == "__main__":
    main()
