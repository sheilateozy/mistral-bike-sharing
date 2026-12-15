"""Command: score every saved decision of one replay label. `python -m velib.agent.evals --label L --out DIR`.

Or, with no agent at all, code's need list against the averages rung on whole Paris
days from the saved Timestral runs: `--code-days FIRST LAST` (dates, 2026-11-20).

Or the forecast metrics (accuracy against averages, honest chances) of the saved
Timestral runs on those days: `--forecast-days FIRST LAST`, which writes summary.json.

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
from velib.agent.evals import forecast_scores, sizing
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
    no_cap: bool,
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
                no_cap=no_cap,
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


async def _forecast_main(days: Sequence[datetime.date], out_dir: pathlib.Path) -> None:
    """Score the saved Timestral runs of the days, on the database the settings name."""
    engine = db.make_engine(DatabaseSettings().database_url)
    try:
        summary = await forecast_scores.score_forecast_days(
            db.make_session_factory(engine),
            first_day=days[0],
            last_day=days[1],
            stations=development_stations(),
            out_dir=out_dir,
        )
    finally:
        await engine.dispose()
    log.info("forecast_scores_written", out_dir=str(out_dir), clocks=summary["clocks"])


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
    which.add_argument(
        "--forecast-days",
        nargs=2,
        type=datetime.date.fromisoformat,
        metavar=("FIRST", "LAST"),
        help="Paris days whose saved Timestral runs get the two forecast metrics",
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
    parser.add_argument(
        "--no-cap",
        action="store_true",
        help="with --code-days: list every candidate, not only the job's first few",
    )
    parser.add_argument("--out", required=True, type=pathlib.Path, help="folder for the results")
    arguments = parser.parse_args(argv)
    if not arguments.code_days and (
        arguments.order or arguments.sizing != "code" or arguments.drop_zero or arguments.no_cap
    ):
        parser.error("--order, --sizing, --drop-zero and --no-cap go with --code-days only")
    configure_logging("INFO")
    if arguments.forecast_days:
        asyncio.run(_forecast_main(arguments.forecast_days, arguments.out))
        return
    asyncio.run(
        _main(
            arguments.label,
            arguments.code_days,
            arguments.order,
            arguments.sizing,
            arguments.drop_zero,
            arguments.no_cap,
            arguments.out,
        )
    )


if __name__ == "__main__":
    main()
