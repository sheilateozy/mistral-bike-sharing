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

from velib.collector.feeds.stations import validate_each
from velib.collector.tables import fifteen_minutes

# Stored in `backfill_log.source` for every row built from the archive.
SOURCE = "huggingface:angelosaadeh/velib"

# Where the archive's daily files sit, under the archives folder.
HUGGING_FACE_FOLDER = "hf_angelosaadeh_velib/snapshots"

_DAY = datetime.timedelta(days=1)


class ArchiveEndsEarlyError(Exception):
    """The archive's files stop before the last reading a load needs."""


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


def _readings(
    snapshots: dict[int, list[dict[str, Any]]],
) -> tuple[list[fifteen_minutes._Reading], int]:
    """Feed-shaped entries by stamp (epoch seconds) as readings, oldest first, and the entries refused."""
    readings = []
    refused = 0
    for epoch, raw_entries in sorted(snapshots.items()):
        entries, skipped = validate_each(fifteen_minutes._StationReading, list(raw_entries))
        refused += skipped
        if entries:
            readings.append(
                fifteen_minutes._Reading(
                    stamp=datetime.datetime.fromtimestamp(epoch, datetime.UTC),
                    stations={entry.station_id: entry for entry in entries},
                )
            )
    return readings, refused


def readings(
    root: pathlib.Path, after: datetime.datetime, until: datetime.datetime
) -> tuple[list[fifteen_minutes._Reading], int]:
    """The archive's snapshots stamped after `after` and up to `until`, oldest first.

    `root` is the folder holding the archive. Also returns how many station
    entries the collector's validator refused (they are in no reading). A day with
    no file simply gives no readings, so a caller whose rows depend on the last
    readings calls `require_past` first.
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


def newest_stamp(root: pathlib.Path) -> datetime.datetime | None:
    """The stamp of the archive's newest snapshot; None when the archive has no snapshot.

    Trusts the file names to sort by date: it reads the last-named file that has rows.
    """
    for file in sorted((root / HUGGING_FACE_FOLDER).glob("*.parquet"), reverse=True):
        stamps = pyarrow.parquet.read_table(file, columns=["src_ts"])["src_ts"].to_pylist()
        if stamps:
            return datetime.datetime.fromtimestamp(max(stamps), datetime.UTC)
    return None


def require_past(root: pathlib.Path, until: datetime.datetime) -> None:
    """Raise ArchiveEndsEarlyError unless the archive has a snapshot stamped after `until`.

    Only a later snapshot shows that every reading up to `until` has been
    published. Without this check a load would build its last marks from the
    readings that happen to be there, and a stored row is never corrected. It
    can't see a file missing from the middle of the archive.
    """
    newest = newest_stamp(root)
    if newest is None or newest <= until:
        found = "has no reading" if newest is None else f"ends at {newest.isoformat()}"
        raise ArchiveEndsEarlyError(
            f"the archive {found}, but this load needs every reading up to "
            f"{until.isoformat()}: download the next day's file, or stop earlier with `before`"
        )
