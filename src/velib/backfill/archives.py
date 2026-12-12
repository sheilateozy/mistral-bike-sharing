"""Read two public archives of the Vélib' feed as the readings the collector's tidy job uses.

Both archives recorded the same `station_status.json` feed the collector fetches,
and saved it as one Parquet file per day. Each snapshot is turned back into the
feed's own entry shape and checked by the collector's own validator, so a value
the collector would refuse is refused here too.

- Hugging Face `angelosaadeh/velib`: about one snapshot a minute. Days are cut at
  Paris midnight. Some snapshots have no mechanical/e-bike split; they are left
  out whole, because the collector needs the split to accept a reading.
- GitHub `tibzsecondaire/velib-data`: a snapshot every 5 minutes at best. Days are
  cut at UTC midnight. It has no total-bikes column: the total is the two bike
  types added up (the Hugging Face archive's total equals that sum on every row).
  A feed file downloaded twice is kept twice; only the first download is used.
"""

import datetime
import enum
import pathlib
from typing import Any

import pyarrow
import pyarrow.compute
import pyarrow.parquet

from velib.collector import tidy
from velib.collector.stations import validate_each


class Archive(enum.StrEnum):
    """An archive a backfilled station row came from; stored in `backfill_log.source`."""

    HUGGING_FACE = "huggingface:angelosaadeh/velib"
    GITHUB = "github:tibzsecondaire/velib-data"


# Where each archive's daily files sit, under the archives folder.
HUGGING_FACE_FOLDER = "hf_angelosaadeh_velib/snapshots"
GITHUB_FOLDER = "github_tibzsecondaire_velib-data/daily"

_DAY = datetime.timedelta(days=1)


def _day_files(
    folder: pathlib.Path, after: datetime.datetime, until: datetime.datetime
) -> list[pathlib.Path]:
    """The daily files that can hold a snapshot stamped after `after` and up to `until`.

    One day more at the end: a Paris day starts before the UTC day of the same
    date, and the GitHub archive files a snapshot by its download time, which can
    fall just after midnight for a stamp just before it.
    """
    day = after.astimezone(datetime.UTC).date()
    last = until.astimezone(datetime.UTC).date() + _DAY
    files = []
    while day <= last:
        file = folder / f"{day.isoformat()}.parquet"
        if file.is_file():
            files.append(file)
        day += _DAY
    return files


def _readings(snapshots: dict[int, list[dict[str, Any]]]) -> tuple[list[tidy._Reading], int]:
    """Feed-shaped entries by stamp (epoch seconds) as readings, oldest first, and the entries refused."""
    readings = []
    refused = 0
    for epoch, raw_entries in sorted(snapshots.items()):
        entries, skipped = validate_each(tidy._StationReading, list(raw_entries))
        refused += skipped
        if entries:
            readings.append(
                tidy._Reading(
                    stamp=datetime.datetime.fromtimestamp(epoch, datetime.UTC),
                    stations={entry.station_id: entry for entry in entries},
                )
            )
    return readings, refused


def _hugging_face(
    root: pathlib.Path, after: datetime.datetime, until: datetime.datetime
) -> tuple[list[tidy._Reading], int]:
    """The Hugging Face snapshots stamped after `after` and up to `until`."""
    snapshots: dict[int, list[dict[str, Any]]] = {}
    for file in _day_files(root / HUGGING_FACE_FOLDER, after, until):
        table = pyarrow.parquet.read_table(
            file,
            filters=[
                ("src_ts", ">", int(after.timestamp())),
                ("src_ts", "<=", int(until.timestamp())),
            ],
        )
        for row in table.to_pylist():
            entry = {
                "station_id": row["station_id"],
                "num_bikes_available": row["bikes"],
                "num_docks_available": row["docks"],
                "is_installed": row["is_installed"],
                "is_renting": row["is_renting"],
                "is_returning": row["is_returning"],
                "last_reported": row["last_reported"],
            }
            if row["mechanical"] is not None and row["ebike"] is not None:
                entry["num_bikes_available_types"] = [
                    {"mechanical": row["mechanical"]},
                    {"ebike": row["ebike"]},
                ]
            snapshots.setdefault(row["src_ts"], []).append(entry)
    return _readings(snapshots)


def _github(
    root: pathlib.Path, after: datetime.datetime, until: datetime.datetime
) -> tuple[list[tidy._Reading], int]:
    """The GitHub snapshots stamped by the feed after `after` and up to `until`."""
    tables = [
        pyarrow.parquet.read_table(
            file, filters=[("feed_updated_at", ">", after), ("feed_updated_at", "<=", until)]
        )
        for file in _day_files(root / GITHUB_FOLDER, after, until)
    ]
    if not tables:
        return [], 0
    table = pyarrow.concat_tables(tables).sort_by("fetched_at")
    # Whole epoch seconds, like the stamp in the feed and in the collector's file names.
    seconds = pyarrow.compute.cast(table["feed_updated_at"], pyarrow.timestamp("s", tz="UTC"))
    reported = pyarrow.compute.cast(table["last_reported"], pyarrow.timestamp("s", tz="UTC"))
    table = table.set_column(
        table.schema.get_field_index("feed_updated_at"),
        "feed_updated_at",
        seconds.cast(pyarrow.int64()),
    ).set_column(
        table.schema.get_field_index("last_reported"),
        "last_reported",
        reported.cast(pyarrow.int64()),
    )
    first_fetch: dict[int, datetime.datetime] = {}
    snapshots: dict[int, list[dict[str, Any]]] = {}
    for row in table.to_pylist():
        epoch = row["feed_updated_at"]
        # Sorted by download time, so the first row seen for a stamp is its first download.
        if first_fetch.setdefault(epoch, row["fetched_at"]) != row["fetched_at"]:
            continue
        mechanical, ebike = row["mechanical"], row["ebike"]
        entry = {
            "station_id": row["station_id"],
            "num_docks_available": row["docks"],
            "is_installed": row["is_installed"],
            "is_renting": row["is_renting"],
            "is_returning": row["is_returning"],
            "last_reported": row["last_reported"],
        }
        if mechanical is not None and ebike is not None:
            entry["num_bikes_available"] = mechanical + ebike
            entry["num_bikes_available_types"] = [{"mechanical": mechanical}, {"ebike": ebike}]
        snapshots.setdefault(epoch, []).append(entry)
    return _readings(snapshots)


def readings(
    archive: Archive, root: pathlib.Path, after: datetime.datetime, until: datetime.datetime
) -> tuple[list[tidy._Reading], int]:
    """One archive's snapshots stamped after `after` and up to `until`, oldest first.

    `root` is the folder holding both archives. Also returns how many station
    entries the collector's validator refused (they are in no reading). A day with
    no file simply gives no readings.
    """
    if archive is Archive.HUGGING_FACE:
        return _hugging_face(root, after, until)
    return _github(root, after, until)
