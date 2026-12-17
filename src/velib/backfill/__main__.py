"""The one-time history backfill, run by hand from a laptop: `python -m velib.backfill <step>`.

Steps, in order:

- `stations`: build `station_status_15min` rows from the minute archive and load them;
- `weather-fetch`: download past forecast runs from Open-Meteo into a local folder;
- `weather-load`: load the downloaded runs into the forecast tables;
- `actuals`: download and load the weather that happened;
- `flows`: build `flows_15min` rows from the minute archive and load them;
- `reference-fetch`: download the official holiday lists into a folder;
- `reference-load`: load the calendar from them, and each station's neighbours.

The database is the one in DATABASE_URL. Every step can be run again: it adds
only what is missing and never changes a row that is already there.

`stations`, `flows` and `weather-load` move millions of rows. Give them `--project`,
`--instance`, `--database` and `--bucket` and the rows travel as files that
Cloud SQL imports itself from the bucket (see `cloud_sql.py`); only a short
merge statement then goes over the DATABASE_URL connection.
"""

import argparse
import asyncio
import concurrent.futures
import datetime
import pathlib
import tempfile

import structlog

from velib.backfill.loading import bulk_save, cloud_sql
from velib.backfill.tables import calendar_and_neighbours, flows, stations, weather
from velib.collector import fetching
from velib.shared import config, database, logs

log = structlog.get_logger()


def _moment(text: str) -> datetime.datetime:
    """A command-line time such as `2026-12-12T10:45Z`; it must name its time zone."""
    moment = datetime.datetime.fromisoformat(text)
    if moment.tzinfo is None:
        raise argparse.ArgumentTypeError(f"{text} has no time zone; end it with Z for UTC")
    return moment


def _bulk_arguments(step: argparse.ArgumentParser) -> None:
    """The bulk path's options: give all four to have Cloud SQL import the rows from a bucket."""
    bulk = step.add_argument_group(
        "bulk path", "send rows as files that Cloud SQL imports itself; without these, INSERTs"
    )
    bulk.add_argument("--project", help="the Google Cloud project of the instance")
    bulk.add_argument("--instance", help="the Cloud SQL instance")
    bulk.add_argument("--database", help="the database in it")
    bulk.add_argument("--bucket", help="a bucket the instance's service account can read")


def _bulk(
    args: argparse.Namespace, session_factory: bulk_save.SessionFactory, folder: str
) -> bulk_save.Bulk | None:
    """The bulk path the command line asks for, writing its files in `folder`; None for INSERTs."""
    given = [args.project, args.instance, args.database, args.bucket]
    if not any(given):
        return None
    if not all(given):
        raise SystemExit("the bulk path needs --project, --instance, --database and --bucket")
    target = cloud_sql.Target(args.project, args.instance, args.database, args.bucket)
    return bulk_save.Bulk(cloud_sql.CloudSqlImporter(target), pathlib.Path(folder), session_factory)


def _parser() -> argparse.ArgumentParser:
    """The command line: one sub-command per step."""
    parser = argparse.ArgumentParser(prog="python -m velib.backfill", description=__doc__)
    steps = parser.add_subparsers(dest="step", required=True)

    for name, text in (
        ("stations", "load station history from the archives"),
        ("flows", "load rider movements worked out from the minute archive"),
    ):
        day_step = steps.add_parser(name, help=text)
        day_step.add_argument("--archives", type=pathlib.Path, required=True)
        day_step.add_argument("--first", type=datetime.date.fromisoformat, required=True)
        day_step.add_argument("--last", type=datetime.date.fromisoformat, required=True)
        day_step.add_argument(
            "--before", type=_moment, required=True, help="the collector's first mark"
        )
        day_step.add_argument("--again", action="store_true", help="redo days already logged")
        day_step.add_argument(
            "--workers", type=int, default=2, help="days built at once; each needs about 2 GB"
        )
        if name == "stations":
            day_step.add_argument("--pause-seconds", type=float, default=1.0)
        _bulk_arguments(day_step)

    for name, text in (
        ("weather-fetch", "download past forecast runs"),
        ("weather-load", "load the downloaded runs"),
    ):
        run_step = steps.add_parser(name, help=text)
        run_step.add_argument("--folder", type=pathlib.Path, required=True)
        run_step.add_argument("--first-run", type=_moment, required=True)
        run_step.add_argument("--last-run", type=_moment, required=True)
        if name == "weather-load":
            run_step.add_argument(
                "--before", type=_moment, required=True, help="the collector's first weather fetch"
            )
            run_step.add_argument("--again", action="store_true", help="redo runs already logged")
            _bulk_arguments(run_step)

    steps.add_parser("reference-fetch", help="download the official holiday lists").add_argument(
        "--folder", type=pathlib.Path, required=True
    )
    reference_step = steps.add_parser(
        "reference-load", help="load the calendar and station neighbours"
    )
    reference_step.add_argument("--folder", type=pathlib.Path, required=True)
    reference_step.add_argument("--first", type=datetime.date.fromisoformat, required=True)
    reference_step.add_argument("--last", type=datetime.date.fromisoformat, required=True)

    actuals_step = steps.add_parser("actuals", help="download and load the weather that happened")
    actuals_step.add_argument("--folder", type=pathlib.Path, required=True)
    actuals_step.add_argument("--first", type=datetime.date.fromisoformat, required=True)
    actuals_step.add_argument("--last", type=datetime.date.fromisoformat, required=True)
    return parser


async def _run(args: argparse.Namespace) -> int:
    """Run the chosen step; returns the number of rows added or files saved."""
    if args.step == "weather-fetch":
        async with fetching.make_http_client() as client:
            return await weather.fetch_runs(
                args.first_run, args.last_run, client=client, folder=args.folder
            )
    if args.step == "reference-fetch":
        async with fetching.make_http_client() as client:
            return await calendar_and_neighbours.fetch(client, args.folder, pause_seconds=1.0)
    engine = database.make_engine(config.DatabaseSettings().database_url)
    session_factory = database.make_session_factory(engine)
    try:
        if args.step == "stations":
            with (
                tempfile.TemporaryDirectory() as folder,
                concurrent.futures.ProcessPoolExecutor(max_workers=args.workers) as executor,
            ):
                return await stations.backfill_stations(
                    args.archives,
                    args.first,
                    args.last,
                    before=args.before,
                    session_factory=session_factory,
                    bulk=_bulk(args, session_factory, folder),
                    again=args.again,
                    executor=executor,
                    build_ahead=args.workers,
                    pause_seconds=args.pause_seconds,
                )
        if args.step == "reference-load":
            added = await calendar_and_neighbours.load(
                args.folder, args.first, args.last, session_factory=session_factory
            )
            log.info("reference_loaded", **added)
            return sum(added.values())
        if args.step == "flows":
            with (
                tempfile.TemporaryDirectory() as folder,
                concurrent.futures.ProcessPoolExecutor(max_workers=args.workers) as executor,
            ):
                return await flows.backfill_flows(
                    args.archives,
                    args.first,
                    args.last,
                    before=args.before,
                    session_factory=session_factory,
                    bulk=_bulk(args, session_factory, folder),
                    again=args.again,
                    executor=executor,
                    build_ahead=args.workers,
                )
        if args.step == "weather-load":
            with tempfile.TemporaryDirectory() as folder:
                return await weather.load_runs(
                    args.first_run,
                    args.last_run,
                    folder=args.folder,
                    session_factory=session_factory,
                    before=args.before,
                    bulk=_bulk(args, session_factory, folder),
                    again=args.again,
                )
        async with fetching.make_http_client() as client:
            return await weather.backfill_actuals(
                args.first,
                args.last,
                client=client,
                folder=args.folder,
                session_factory=session_factory,
            )
    finally:
        await engine.dispose()


def main() -> None:
    """Parse the command line, run the step, and log what it added."""
    args = _parser().parse_args()
    logs.configure_logging("INFO")
    added = asyncio.run(_run(args))
    log.info("backfill_step_done", step=args.step, added=added)


if __name__ == "__main__":
    main()
