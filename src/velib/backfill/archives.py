"""Read the public minute archive of the Vélib' feed as the readings the collector's tidy job uses.

The archive (Hugging Face `angelosaadeh/velib`) recorded the same
`station_status.json` feed the collector fetches, about one snapshot a minute,
and saved it as one Parquet file per day, cut at Paris midnight. Each snapshot
is turned back into the feed's own entry shape and checked by the collector's
own validator, so a value the collector would refuse is refused here too. Some
snapshots have no mechanical/e-bike split; they are left out whole, because the
collector needs the split to accept a reading.
"""

import datetime
import pathlib
from typing import Any

import pyarrow
import pyarrow.parquet

from velib.collector import tidy
from velib.collector.stations import validate_each

# Stored in `backfill_log.source` for every row built from the archive.
SOURCE = "huggingface:angelosaadeh/velib"

# Where the archive's daily files sit, under the archives folder.
HUGGING_FACE_FOLDER = "hf_angelosaadeh_velib/snapshots"

_DAY = datetime.timedelta(days=1)


def _day_files(
    folder: pathlib.Path, after: datetime.datetime, until: datetime.datetime
) -> list[pathlib.Path]:
    """The daily files that can hold a snapshot stamped after `after` and up to `until`.

    One day more at the end: a Paris day starts before the UTC day of the same date.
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


def readings(
    root: pathlib.Path, after: datetime.datetime, until: datetime.datetime
) -> tuple[list[tidy._Reading], int]:
    """The archive's snapshots stamped after `after` and up to `until`, oldest first.

    `root` is the folder holding the archive. Also returns how many station
    entries the collector's validator refused (they are in no reading). A day with
    no file simply gives no readings.
    """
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
