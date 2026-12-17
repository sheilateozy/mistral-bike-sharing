"""Small Vélib' feed files in the live feed's exact shape, for tests.

Each builder returns what the feed would send: a JSON body as bytes, with the
file's own timestamp in `lastUpdatedOther` (epoch seconds), like the real one.
"""

import datetime
import gzip
import json
from collections.abc import Sequence

from velib.collector.feeds.stations import status_name
from velib.shared.raw_files import ObjectStore


def epoch(moment: datetime.datetime) -> int:
    """`moment` as whole epoch seconds, the way the feed writes times."""
    return int(moment.timestamp())


def status_entry(
    station_id: int,
    *,
    mechanical: int,
    ebikes: int,
    docks: int,
    last_reported: datetime.datetime | None,
    installed: int = 1,
    renting: int = 1,
    returning: int = 1,
) -> dict[str, object]:
    """One station in `station_status.json`; a None `last_reported` is written as 0."""
    bikes = mechanical + ebikes
    return {
        "station_id": station_id,
        "num_bikes_available": bikes,
        "numBikesAvailable": bikes,
        "num_bikes_available_types": [{"mechanical": mechanical}, {"ebike": ebikes}],
        "num_docks_available": docks,
        "numDocksAvailable": docks,
        "is_installed": installed,
        "is_returning": returning,
        "is_renting": renting,
        "last_reported": epoch(last_reported) if last_reported else 0,
        "stationCode": str(station_id % 100_000),
        "station_opening_hours": None,
    }


def information_entry(
    station_id: int, *, name: str, capacity: int, lat: float = 48.865983, lon: float = 2.275725
) -> dict[str, object]:
    """One station in `station_information.json`."""
    return {
        "station_id": station_id,
        "stationCode": str(station_id % 100_000),
        "name": name,
        "lat": lat,
        "lon": lon,
        "capacity": capacity,
        "station_opening_hours": None,
    }


def feed_body(stamp: datetime.datetime, stations: Sequence[object]) -> bytes:
    """A whole feed file, stamped `stamp`, as the server sends it.

    `stations` are usually entries from the builders above; tests pass odd values
    too, to check they are skipped.
    """
    return json.dumps(
        {"lastUpdatedOther": epoch(stamp), "ttl": 3600, "data": {"stations": list(stations)}}
    ).encode()


async def put_status(
    store: ObjectStore, stamp: datetime.datetime, stations: Sequence[object]
) -> None:
    """Save a raw status file straight into the store, as the fetch job would."""
    await store.create(status_name(stamp), gzip.compress(feed_body(stamp, stations), mtime=0))
