"""Small copies of the public Vélib' minute archive, in its exact file shape, for tests.

A snapshot is `(stamp, stations)`: the feed's own timestamp and one `Station` per
station in it. The writer puts each snapshot in the daily file the real archive
would: it cuts days at Paris midnight.
"""

import dataclasses
import datetime
import pathlib
import zoneinfo
from collections.abc import Sequence

import pyarrow
import pyarrow.parquet

from velib.backfill import minute_archive

PARIS = zoneinfo.ZoneInfo("Europe/Paris")
# The real archive has later days by the time a day is loaded. The copies get one
# snapshot here, after every day a test loads, unless a test says the archive stops.
LATER_DAY = datetime.datetime(2027, 1, 1, 12, 0, tzinfo=datetime.UTC)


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


def write_hugging_face(
    root: pathlib.Path, snapshots: Sequence[Snapshot], *, goes_on: bool = True
) -> None:
    """Write `snapshots` under `root` as the Hugging Face archive stores them.

    Its `bikes` column is the two bike types added up; without the split it is
    written as the number of docks, so a test can tell the snapshot was not used.
    With `goes_on`, the archive also has one snapshot at LATER_DAY, as the real one
    has later days; without it, the archive stops at the last of `snapshots`.
    """
    rows_by_day: dict[datetime.date, list[dict[str, object]]] = {}
    if goes_on:
        later = Station(1, mechanical=1, ebikes=0, docks=1, last_reported=LATER_DAY)
        snapshots = [*snapshots, (LATER_DAY, [later])]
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
    _write(root / minute_archive.HUGGING_FACE_FOLDER, _HUGGING_FACE_SCHEMA, rows_by_day)
