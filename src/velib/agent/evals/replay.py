"""The replay: play the real riders of the next 3 hours against a count and a move.

Pure arithmetic, no database. Riders come in slices, each an hour or a quarter-hour;
`play` counts in slices, and the caller turns a move's hour into a slice. See `play`
for the rules.
"""

import dataclasses
from collections.abc import Sequence
from typing import Literal

type Direction = Literal["add_bikes", "remove_bikes"]


@dataclasses.dataclass(frozen=True)
class Move:
    """A move: `bikes` bikes in `direction`, made at the start of slice `at_hour`.

    For code, the agent and hindsight it is an hour (0, 1 or 2); `play` reads it as
    the index of a slice, so in 15-minute play the caller multiplies it by 4 first.
    """

    direction: Direction | None
    bikes: int
    at_hour: int


NO_MOVE = Move(direction=None, bikes=0, at_hour=0)


@dataclasses.dataclass(frozen=True)
class HourRiders:
    """The riders of one slice (an hour or a quarter-hour): who wanted a bike, and a dock."""

    pickups: float
    returns: float


@dataclasses.dataclass(frozen=True)
class TurnedAway:
    """Riders turned away: no bike to take, and no free dock to return to."""

    no_bike: float
    no_dock: float

    @property
    def total(self) -> float:
        """Both kinds together."""
        return self.no_bike + self.no_dock


def play(
    start: int,
    docks: int,
    riders: Sequence[HourRiders],
    *moves: Move,
) -> TurnedAway:
    """Riders turned away when `riders` play, slice by slice, against a station of `start` bikes.

    The total of `play_slices`.
    """
    lost = play_slices(start, docks, riders, *moves)
    return TurnedAway(
        no_bike=sum(one.no_bike for one in lost), no_dock=sum(one.no_dock for one in lost)
    )


def play_slices(
    start: int,
    docks: int,
    riders: Sequence[HourRiders],
    *moves: Move,
) -> list[TurnedAway]:
    """Riders turned away in each slice when `riders` play against a station of `start` bikes.

    At the start of slice `move.at_hour` (0 is now) the count changes by each move,
    in the order given, and never goes below 0 or above `docks`. In each slice the
    returns are added and the pick-ups taken off: whatever goes above `docks` is
    riders with no dock, below 0 riders with no bike, and the count is brought back
    inside. Within one slice the two cancel first, whatever order they came in, so
    riders turned away inside a slice that empties and refills are not seen. A move
    of 0 bikes, or with no direction, changes nothing.
    """
    count = float(start)
    lost = []
    for hour, seen in enumerate(riders):
        for move in moves:
            if hour == move.at_hour and move.direction is not None:
                change = move.bikes if move.direction == "add_bikes" else -move.bikes
                count = min(max(count + change, 0.0), float(docks))
        count += seen.returns - seen.pickups
        no_bike = no_dock = 0.0
        if count < 0:
            no_bike = -count
            count = 0.0
        elif count > docks:
            no_dock = count - docks
            count = float(docks)
        lost.append(TurnedAway(no_bike=no_bike, no_dock=no_dock))
    return lost


def hour_riders(
    pickups: int,
    returns: int,
    minutes_empty: int,
    minutes_full: int,
    usual_pickups: float | None,
    usual_returns: float | None,
) -> HourRiders:
    """One hour's real riders: those counted plus an estimate for the minutes empty or full.

    While a station is empty nobody can take a bike, so its pick-ups are not
    seen; while it is full, its returns. Each side's hidden riders are its usual
    rate per hour, over 60, times the minutes the station sat empty (pick-ups) or
    full (returns). A minute is one reading. A side with no usual rate adds none.
    """
    return HourRiders(
        pickups=pickups + (usual_pickups or 0.0) / 60 * minutes_empty,
        returns=returns + (usual_returns or 0.0) / 60 * minutes_full,
    )
