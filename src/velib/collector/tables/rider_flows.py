"""Rider movements at each station, worked out from the minute readings.

The feed never says "a bike was taken". It only says how many bikes a station
holds, about once a minute. So a movement is read off the change between one
reading and the next:

- the count fell by n: n **pickups**; it rose by n: n **returns**;
- unless the station's count changed by 10 or more between two readings at most
  5 minutes apart. Riders almost never do that; the operator's vans do. Every
  change in that direction between those two readings is then **truck_in** (a
  rise) or **truck_out** (a fall), and is in neither rider column;
- two readings more than 5 minutes apart are not compared: nobody saw when the
  bikes moved, so that change is in no column.

Each change belongs to the 15-minute mark of its later reading, with the same
marks and window as `station_status_15min`: the first quarter hour at or after
the reading's stamp.

Measured on the public minute archive, 2 to 8 November 2026 (15.1 million pairs
of readings): 99.5% of pairs are at most 75 seconds apart and none more than 150;
changes of 1 to 5 bikes carry 99.90% of all bikes moved, 6 to 9 carry 0.08%, 10
or more 0.02%. The 10-in-5-minutes rule moves 0.3% of bikes to the truck columns,
three quarters of them between 20:00 and 05:00 Paris time, when few people ride.
A change of 6 to 9 that is not part of such a visit stays with the riders.

What these numbers can't see: a bike taken and another returned between two
readings cancel out, so every column is a lower bound.

`flow_rows` is pure: it reads no file and no clock. History (the backfill) and
any later live job call it with the same kind of readings, so both mean the same.
"""

import collections
import datetime
from collections.abc import Iterable

from velib.collector.tables import fifteen_minutes

WINDOW = fifteen_minutes.STEP
MAX_GAP = datetime.timedelta(minutes=5)
TRUCK_BIKES = 10
TRUCK_WITHIN = datetime.timedelta(minutes=5)
# Readings the caller must also pass, around the marks it wants. Before: the reading a
# window's first change starts from (up to MAX_GAP earlier) and the start of a truck
# visit that reaches into the window (up to TRUCK_WITHIN earlier). After: the rest of a
# visit that starts in the window.
CONTEXT_BEFORE = max(MAX_GAP, TRUCK_WITHIN)
CONTEXT_AFTER = TRUCK_WITHIN

_COLUMNS = ("pickups", "returns", "truck_in", "truck_out", "steps")


def _truck_steps(stamps: list[datetime.datetime], bikes: list[int]) -> set[int]:
    """Which changes are a truck's. Change `i` is the one from reading `i - 1` to reading `i`."""
    found: set[int] = set()
    # Most stations never move 10 bikes in the readings given: skip the pair search for them.
    if max(bikes) - min(bikes) < TRUCK_BIKES:
        return found
    for start, start_stamp in enumerate(stamps):
        end = start + 1
        while end < len(stamps) and stamps[end] - start_stamp <= TRUCK_WITHIN:
            net = bikes[end] - bikes[start]
            if abs(net) >= TRUCK_BIKES:
                found.update(
                    step
                    for step in range(start + 1, end + 1)
                    if (bikes[step] - bikes[step - 1]) * net > 0
                )
            end += 1
    return found


def flow_rows(
    readings: Iterable[fifteen_minutes._Reading],
    first_mark: datetime.datetime,
    last_mark: datetime.datetime,
) -> list[dict[str, object]]:
    """The `flows_15min` rows of every station for the marks `first_mark` to `last_mark`.

    `readings` must hold every reading stamped after `first_mark - WINDOW -
    CONTEXT_BEFORE` and up to `last_mark + CONTEXT_AFTER`; with fewer, changes at
    the edges are missed or a truck visit is taken for riders. A station gets a
    row for a mark when at least one pair of its readings was compared there,
    zeros included. Rows come sorted by mark, then station.
    """
    stamps: dict[int, list[datetime.datetime]] = collections.defaultdict(list)
    bikes: dict[int, list[int]] = collections.defaultdict(list)
    for reading in sorted(readings, key=lambda reading: reading.stamp):
        for station_id, entry in reading.stations.items():
            stamps[station_id].append(reading.stamp)
            bikes[station_id].append(entry.num_bikes_available)
    totals: dict[tuple[datetime.datetime, int], dict[str, int]] = {}
    for station_id, station_stamps in stamps.items():
        counts = bikes[station_id]
        trucks = _truck_steps(station_stamps, counts)
        for step in range(1, len(counts)):
            mark = fifteen_minutes._mark_of(station_stamps[step])
            if (
                not first_mark <= mark <= last_mark
                or station_stamps[step] - station_stamps[step - 1] > MAX_GAP
            ):
                continue
            row = totals.setdefault((mark, station_id), dict.fromkeys(_COLUMNS, 0))
            row["steps"] += 1
            change = counts[step] - counts[step - 1]
            if step in trucks:
                row["truck_in" if change > 0 else "truck_out"] += abs(change)
            else:
                row["returns" if change > 0 else "pickups"] += abs(change)
    return [
        {"station_id": station_id, "ts": mark, **totals[mark, station_id]}
        for mark, station_id in sorted(totals)
    ]
