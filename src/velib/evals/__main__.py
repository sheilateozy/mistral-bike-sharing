"""Command: replay the days of one replay label with its saved decisions. `python -m velib.evals --label L --out DIR`.

Or the forecast accuracy (against averages) of the saved Timestral runs on whole Paris
days: `--forecast-days FIRST LAST` (dates, 2026-11-20), which writes summary.json.

Or score every run set's saved runs and days and write the score rows to
`agent.evals`: `--write-scores` (day_saves_so_far, day_saves, period_saves and
forecast_accuracy, for every run set, replay labels included; see
velib.evals.saving.write for which rows the activity page reads). With
`--live`, the live set alone: what the agent job's pod runs after each agent hour
(velib.evals.saving.job_then_scores). The live write then judges, grounded and sound,
every live run of the last 24 hours that has no row yet, in the time left of its
`job_then_scores.WRITER_SECONDS`: the score rows always come first. `--seconds N` gives
the write another budget and `--all-runs` judges every live run still without a
row: the last write after the live week (deploy/agent-job/final-scores.yaml).

`--write-scores --label L` writes the score rows of that one replay label, and touches
no other set's: a development day on the live database must not rewrite the live rows.
Add `--with-live` for a past set, a replay of the live week's hours before the live job
started (labels `past-2026-12-12` and on): each of its Paris days is replayed once with
the live hours of that day joined in, both sets' moves in one world (a live decision
wins a station and clock), and the rows are written under the label alone. Its day
rows are then the whole day's joint score, which the activity page's live week reads.

Or judge a replay label's runs, grounded and sound, and write their rows: `--judge
--label L`, or the live runs with `--judge --live`. Runs already judged are skipped;
`--redo` judges them all again. This calls
Claude on the Anthropic key (ANTHROPIC_API_KEY).

Reads the database named by DATABASE_URL. Only `--write-scores` and `--judge` write to it, and only to `agent.evals`. The other results go to DIR: whole_day.csv, day_hours.csv,
summary.json and report.md.
"""

import argparse
import asyncio
import datetime
import pathlib
from collections.abc import Sequence

import structlog

from velib.agent import tables
from velib.agent.job.run import RunSet
from velib.agent.job.setup.settings import development_stations
from velib.evals.forecast import accuracy as forecast_scores
from velib.evals.judges import run as judges
from velib.evals.judges.claude import make_asker
from velib.evals.moves.score import score_label
from velib.evals.saving import write
from velib.evals.saving.job_then_scores import WRITER_SECONDS
from velib.shared import db
from velib.shared.config import DatabaseSettings
from velib.shared.logs import configure_logging

log = structlog.get_logger()


# Time kept back at the end of the live write, so the judges stop before it is stopped.
JUDGE_MARGIN_SECONDS = 15


def _now() -> datetime.datetime:
    """The wall clock, in UTC."""
    return datetime.datetime.now(datetime.UTC)


async def _main(label: str, out_dir: pathlib.Path) -> None:
    """Score the label, on the database the settings name."""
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
        label=summary["label"],
        out_dir=str(out_dir),
        days={
            period: summary[period]["days"]
            for period in ("dev", "held_out", "after")
            if period in summary
        },
    )


async def _write_main(
    *,
    live_only: bool,
    label: str | None = None,
    seconds: float = WRITER_SECONDS,
    all_runs: bool = False,
    with_live: bool = False,
) -> None:
    """Score every run set (or the live one, or one replay label) and write its rows.

    Each set is scored whole, every hour so far, so a run that was missed is caught
    up by the next. Live, the judges then catch up the last 24 hours' runs (every
    live run with `all_runs`) in what is left of `seconds`.
    """
    started = asyncio.get_running_loop().time()
    engine = db.make_engine(DatabaseSettings().database_url)
    try:
        sessions = db.make_session_factory(engine)
        if live_only:
            run_sets = [RunSet(tables.RunKind.LIVE, None)]
        elif label is not None:
            run_sets = [RunSet(tables.RunKind.REPLAY, label)]
        else:
            run_sets = await write.run_sets(sessions)
        for run_set in run_sets:
            rows = await write.write_scores(
                sessions, run_set, development_stations(), with_live=with_live
            )
            log.info(
                "eval_scores_written",
                run_kind=run_set.run_kind,
                label=run_set.label,
                rows=len(rows),
            )
        if live_only:
            spent = asyncio.get_running_loop().time() - started
            await judges.judge_set(
                sessions,
                make_asker,
                run_kind=tables.RunKind.LIVE,
                label=None,
                since=None if all_runs else _now() - judges.CATCH_UP,
                seconds=max(seconds - JUDGE_MARGIN_SECONDS - spent, 0.0),
            )
    finally:
        await engine.dispose()


async def _judge_main(label: str | None, *, redo: bool) -> None:
    """Judge the replay label's runs that lack a row (all with `redo`); None is the live set's."""
    engine = db.make_engine(DatabaseSettings().database_url)
    try:
        await judges.judge_set(
            db.make_session_factory(engine),
            make_asker,
            run_kind=tables.RunKind.LIVE if label is None else tables.RunKind.REPLAY,
            label=label,
            redo=redo,
        )
    finally:
        await engine.dispose()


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


def _check(parser: argparse.ArgumentParser, arguments: argparse.Namespace) -> None:
    """Stop with a usage error when the arguments don't go together."""
    days = arguments.forecast_days is not None
    live_judge = arguments.judge and arguments.live
    if arguments.label is None and not (days or arguments.write_scores or live_judge):
        parser.error("say what to score: --label, --forecast-days or --write-scores")
    if arguments.label is not None and (days or arguments.live):
        parser.error("--label doesn't go with --forecast-days or --live")
    if arguments.judge and (arguments.write_scores or days):
        parser.error("--judge goes with --label or --live only")
    if arguments.redo and not arguments.judge:
        parser.error("--redo goes with --judge only")
    writes_no_file = arguments.write_scores or arguments.judge
    if (arguments.out is None) != writes_no_file:
        parser.error("--out is needed, except with --write-scores or --judge, which write no file")
    if arguments.live and not (arguments.write_scores or arguments.judge):
        parser.error("--live goes with --write-scores or --judge only")
    hourly = arguments.write_scores and arguments.live
    if (arguments.seconds is not None or arguments.all_runs) and not hourly:
        parser.error("--seconds and --all-runs go with --write-scores --live only")
    if arguments.with_live and not (arguments.write_scores and arguments.label is not None):
        parser.error("--with-live goes with --write-scores --label only")
    if arguments.seconds is not None and arguments.seconds <= JUDGE_MARGIN_SECONDS:
        parser.error(f"--seconds must be more than {JUDGE_MARGIN_SECONDS}")


def main(argv: Sequence[str] | None = None) -> None:
    """Parse the arguments and score the label."""
    parser = argparse.ArgumentParser(
        description="Replay the days of one label's saved moves.", allow_abbrev=False
    )
    parser.add_argument("--label", help="the replay label, such as trace-read-a")
    which = parser.add_mutually_exclusive_group()
    which.add_argument(
        "--forecast-days",
        nargs=2,
        type=datetime.date.fromisoformat,
        metavar=("FIRST", "LAST"),
        help="Paris days whose saved Timestral runs get the forecast accuracy score",
    )
    which.add_argument(
        "--write-scores",
        action="store_true",
        help="score every run set, or the one --label names, and write its rows to agent.evals",
    )
    parser.add_argument(
        "--live",
        action="store_true",
        help="with --write-scores or --judge: the live set alone, not the replay labels",
    )
    parser.add_argument(
        "--seconds",
        type=float,
        help=(
            f"with --live: the write's whole budget, the judges included "
            f"(default {WRITER_SECONDS}, the hourly pod's)"
        ),
    )
    parser.add_argument(
        "--all-runs",
        action="store_true",
        help="with --live: judge every live run still without a row, not only the last 24 hours",
    )
    parser.add_argument(
        "--with-live",
        action="store_true",
        help=(
            "with --write-scores --label: score the label's days with the live hours of "
            "those days joined in, as one replay; the rows are the label's"
        ),
    )
    parser.add_argument(
        "--judge",
        action="store_true",
        help="with --label or --live: judge the set's runs, grounded and sound",
    )
    parser.add_argument(
        "--redo", action="store_true", help="with --judge: judge runs already judged again"
    )
    parser.add_argument("--out", type=pathlib.Path, help="folder for the results")
    arguments = parser.parse_args(argv)
    _check(parser, arguments)
    configure_logging("INFO")
    if arguments.write_scores:
        asyncio.run(
            _write_main(
                live_only=arguments.live,
                label=arguments.label,
                seconds=arguments.seconds or WRITER_SECONDS,
                all_runs=arguments.all_runs,
                with_live=arguments.with_live,
            )
        )
        return
    if arguments.judge:
        asyncio.run(_judge_main(arguments.label, redo=arguments.redo))
        return
    if arguments.forecast_days:
        asyncio.run(_forecast_main(arguments.forecast_days, arguments.out))
        return
    asyncio.run(_main(arguments.label, arguments.out))


if __name__ == "__main__":
    main()
