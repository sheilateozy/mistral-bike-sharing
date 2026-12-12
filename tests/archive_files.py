"""Small copies of the two public Vélib' archives, in their exact file shapes, for tests.

A snapshot is `(stamp, stations)`: the feed's own timestamp and one `Station` per
station in it. The writers put each snapshot in the daily file the real archive
would: the Hugging Face archive cuts days at Paris midnight, the GitHub one at
UTC midnight.
"""

import dataclasses
import datetime
import pathlib
import zoneinfo
from collections.abc import Sequence

import pyarrow
import pyarrow.parquet

from velib.backfill import archives

PARIS = zoneinfo.ZoneInfo("Europe/Paris")


@dataclasses.dataclass(frozen=True)
class Station:
    """One station in one snapshot; `mechanical=None` is a snapshot without the bike-type split."""

    station_id: int
    mechanical: int | None
    ebikes: int | None
    docks: int
    last_reported: datetime.datetime
    installed: bool = True
    renting: bool = True
    returning: bool = True


type Snapshot = tuple[datetime.datetime, Sequence[Station]]

_HUGGING_FACE_SCHEMA = pyarrow.schema(
    [
        ("src_ts", pyarrow.int64()),
        ("station_id", pyarrow.int64()),
        ("bikes", pyarrow.int16()),
        ("docks", pyarrow.int16()),
        ("mechanical", pyarrow.int16()),
        ("ebike", pyarrow.int16()),
        ("last_reported", pyarrow.int64()),
        ("is_installed", pyarrow.int8()),
        ("is_renting", pyarrow.int8()),
        ("is_returning", pyarrow.int8()),
    ]
)
_UTC_TIME = pyarrow.timestamp("us", tz="UTC")
_GITHUB_SCHEMA = pyarrow.schema(
    [
        ("fetched_at", _UTC_TIME),
        ("feed_updated_at", _UTC_TIME),
        ("station_id", pyarrow.int64()),
        ("mechanical", pyarrow.int16()),
        ("ebike", pyarrow.int16()),
        ("docks", pyarrow.int16()),
        ("is_installed", pyarrow.bool_()),
        ("is_renting", pyarrow.bool_()),
        ("is_returning", pyarrow.bool_()),
        ("last_reported", _UTC_TIME),
    ]
)


def _write(
    folder: pathlib.Path,
    schema: pyarrow.Schema,
    rows_by_day: dict[datetime.date, list[dict[str, object]]],
) -> None:
    """Write one Parquet file per day into `folder`."""
    folder.mkdir(parents=True, exist_ok=True)
    for day, rows in rows_by_day.items():
        pyarrow.parquet.write_table(
            pyarrow.Table.from_pylist(rows, schema=schema), folder / f"{day.isoformat()}.parquet"
        )


def write_hugging_face(root: pathlib.Path, snapshots: Sequence[Snapshot]) -> None:
    """Write `snapshots` under `root` as the Hugging Face archive stores them.

    Its `bikes` column is the two bike types added up; without the split it is
    written as the number of docks, so a test can tell the snapshot was not used.
    """
    rows_by_day: dict[datetime.date, list[dict[str, object]]] = {}
    for stamp, stations in snapshots:
        for station in stations:
            split = station.mechanical is not None and station.ebikes is not None
            rows_by_day.setdefault(stamp.astimezone(PARIS).date(), []).append(
                {
                    "src_ts": int(stamp.timestamp()),
                    "station_id": station.station_id,
                    "bikes": (station.mechanical or 0) + (station.ebikes or 0)
                    if split
                    else station.docks,
                    "docks": station.docks,
                    "mechanical": station.mechanical,
                    "ebike": station.ebikes,
                    "last_reported": int(station.last_reported.timestamp()),
                    "is_installed": int(station.installed),
                    "is_renting": int(station.renting),
                    "is_returning": int(station.returning),
                }
            )
    _write(root / archives.HUGGING_FACE_FOLDER, _HUGGING_FACE_SCHEMA, rows_by_day)


def write_github(
    root: pathlib.Path,
    snapshots: Sequence[Snapshot],
    *,
    fetch_delay: datetime.timedelta = datetime.timedelta(seconds=7),
) -> None:
    """Write `snapshots` under `root` as the GitHub archive stores them.

    Each snapshot was downloaded `fetch_delay` after the feed stamped it. Calling
    this twice with different delays writes the same day file twice, so use
    `github_rows` and one `write_github_rows` call for a snapshot fetched twice.
    """
    write_github_rows(root, github_rows(snapshots, fetch_delay=fetch_delay))


def github_rows(
    snapshots: Sequence[Snapshot], *, fetch_delay: datetime.timedelta
) -> list[dict[str, object]]:
    """The GitHub archive's rows for `snapshots`, each downloaded `fetch_delay` after its stamp."""
    return [
        {
            "fetched_at": stamp + fetch_delay,
            "feed_updated_at": stamp,
            "station_id": station.station_id,
            "mechanical": station.mechanical,
            "ebike": station.ebikes,
            "docks": station.docks,
            "is_installed": station.installed,
            "is_renting": station.renting,
            "is_returning": station.returning,
            "last_reported": station.last_reported,
        }
        for stamp, stations in snapshots
        for station in stations
    ]


def write_github_rows(root: pathlib.Path, rows: Sequence[dict[str, object]]) -> None:
    """Write GitHub-archive rows under `root`, one file per UTC day of `fetched_at`."""
    rows_by_day: dict[datetime.date, list[dict[str, object]]] = {}
    for row in rows:
        fetched_at = row["fetched_at"]
        assert isinstance(fetched_at, datetime.datetime)
        rows_by_day.setdefault(fetched_at.astimezone(datetime.UTC).date(), []).append(row)
    _write(root / archives.GITHUB_FOLDER, _GITHUB_SCHEMA, rows_by_day)
