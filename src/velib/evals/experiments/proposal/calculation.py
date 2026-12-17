"""The calculation that used to propose each station's move, kept for this experiment only.

Until 17 December 2026 the hourly job worked out a move for every station on its need
list, and the agent kept or changed it. The agent now chooses the move itself. This is
that calculation, unchanged, fed from the facts the agent's brief holds:

- The side that is likelier to happen sets the direction: take bikes away from a station
  that may fill, add them to one that may empty. A tie goes to the side that comes first,
  then to adding bikes.
- The deadline is the start of the first hour in which that side is likely, or now when
  the station is already full or empty.
- The size is the fewest bikes that turn away the fewest riders, playing Timestral's
  average pick-ups and returns over the three hours.
"""

import dataclasses
import math
from collections.abc import Sequence
from typing import Final, Literal

from velib.agent.review.station.facts import StationFacts

type Direction = Literal["add_bikes", "remove_bikes"]

# A side is likely from this chance: 1%, the lowest of Timestral's levels.
LIKELY: Final = 0.01
# Two counts of riders turned away closer than this are the same count: float error.
SAME_RIDERS: Final = 1e-9


@dataclasses.dataclass(frozen=True)
class Proposal:
    """The move the calculation proposes; 0 bikes, with no direction or time, is no move."""

    direction: Direction | None
    bikes_needed: int
    by_when: str | None


NO_MOVE: Final = Proposal(direction=None, bikes_needed=0, by_when=None)


def propose(facts: StationFacts) -> Proposal:
    """The calculation's move for one station at one clock; none for one not on the need list."""
    if not facts.on_need_list:
        return NO_MOVE
    full = [step.chance_full for step in facts.steps]
    empty = [step.chance_empty for step in facts.steps]
    fill_step, empty_step = _first_likely(full), _first_likely(empty)
    if fill_step is None and empty_step is None:
        return NO_MOVE
    # The side that happens; of both, the likelier, then the earlier, then emptying.
    removing = empty_step is None or (
        fill_step is not None and (max(full), -fill_step) > (max(empty), -empty_step)
    )
    direction: Direction = "remove_bikes" if removing else "add_bikes"
    first_step = (fill_step if removing else empty_step) or 0
    now = facts.bikes_now >= facts.docks or facts.bikes_now <= 0
    # The first hour starts at the clock itself, so a move due by then is due now.
    starts = ("now", *facts.by_when_choices)
    bikes = bikes_needed(
        facts.bikes_now,
        facts.docks,
        direction,
        max(first_step if not now else 0, 1),
        pickups=[step.pickups_average for step in facts.steps],
        returns=[step.returns_average for step in facts.steps],
    )
    if bikes == 0:
        return NO_MOVE
    return Proposal(
        direction=direction,
        bikes_needed=bikes,
        by_when="now" if now else starts[first_step - 1],
    )


def _first_likely(chances: Sequence[float]) -> int | None:
    """The first step (1 to 3) whose chance reaches `LIKELY`, or None."""
    return next((step for step, chance in enumerate(chances, start=1) if chance >= LIKELY), None)


def bikes_needed(
    bikes: int,
    docks: int,
    direction: Direction,
    at_step: int,
    *,
    pickups: Sequence[float],
    returns: Sequence[float],
) -> int:
    """The smallest whole number of bikes that turns away the fewest riders; can be 0.

    The bikes move at the start of `at_step`. `pickups` and `returns` are each step's.
    """
    room = bikes if direction == "remove_bikes" else docks - bikes
    best_x, best = 0, math.inf
    for x in range(room + 1):
        change = x if direction == "add_bikes" else -x
        lost = _turned_away(bikes, docks, change, at_step, pickups=pickups, returns=returns)
        if lost < best - SAME_RIDERS:
            best_x, best = x, lost
    return best_x


def _turned_away(
    bikes: int,
    docks: int,
    change: int,
    at_step: int,
    *,
    pickups: Sequence[float],
    returns: Sequence[float],
) -> float:
    """Riders turned away over the steps if the count changes by `change` at the start of `at_step`."""
    count, lost = float(bikes), 0.0
    for step, (taken, brought) in enumerate(zip(pickups, returns, strict=True), start=1):
        if step == at_step:
            count += change
        count += brought - taken
        lost += max(0.0, count - docks) + max(0.0, -count)
        count = min(max(count, 0.0), float(docks))
    return lost
