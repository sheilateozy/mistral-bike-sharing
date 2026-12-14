"""The rungs code works out alone: the best move with hindsight, and the averages need list."""

import dataclasses
from collections.abc import Sequence

from velib.agent.evals.replay import NO_MOVE, Direction, HourRiders, Move, play
from velib.agent.job.needs import STEPS, whole

# Two sums of riders this close are the same number, so the smaller move wins.
_SAME = 1e-9


@dataclasses.dataclass(frozen=True)
class AveragesNeed:
    """One station flagged by the averages rung: its move, and the riders it sorts by.

    `first_step` is the first step (1 to 3) at which the usual flows reach full or empty.
    """

    station_id: int
    move: Move
    riders_expected: float
    first_step: int


def hindsight(start: int, docks: int, riders: Sequence[HourRiders], *, per_hour: int = 1) -> Move:
    """The move that turns away the fewest of `riders`: the hindsight rung's answer.

    `riders` are in slices, `per_hour` of them to an hour. Every direction, number
    of bikes (up to the room there is) and hour (0 to 2) is tried: a move is made at
    the start of an hour, as code's and the agent's are. Of moves that tie, the
    fewest bikes wins, then the earliest hour, then adding. So a station where
    nothing helps gets no move. The move returned counts its time in hours.
    """
    best, lowest = NO_MOVE, play(start, docks, riders, NO_MOVE).total
    for bikes in range(1, docks + 1):
        for at_hour in range(len(riders) // per_hour):
            for direction, room in (("add_bikes", docks - start), ("remove_bikes", start)):
                if bikes > room:
                    continue
                lost = play(start, docks, riders, Move(direction, bikes, at_hour * per_hour)).total
                if lost < lowest - _SAME:
                    best, lowest = Move(direction, bikes, at_hour), lost
    return best


def averages_need(
    station_id: int, *, bikes: int, docks: int, usual: Sequence[HourRiders] | None
) -> AveragesNeed | None:
    """The averages rung's need for one station, or None when it is not a candidate.

    The spec's ladder: code's steps with the usual pick-ups and returns in place
    of Timestral's. The count runs from `bikes`, adding each step's usual returns
    and taking off its usual pick-ups, with nothing clipped. A rounded count at or
    above `docks` is full, at or below 0 empty. If it reaches both, the earlier
    step wins, then adding bikes. The deadline is "now" (hour 0) when the station
    is full or empty already, else the start of the first step that reaches it.
    The bikes are sized as code sizes them, on the usual flows: the smallest
    number that turns away the fewest riders. Riders expected are the usual
    returns over 3 steps when removing, the usual pick-ups when adding. A station
    missing a usual value for any of the 3 hours is never a candidate.
    """
    if usual is None or len(usual) != STEPS:
        return None
    count = float(bikes)
    fill_step = empty_step = None
    for step, riders in enumerate(usual, start=1):
        count += riders.returns - riders.pickups
        if fill_step is None and whole(count) >= docks:
            fill_step = step
        if empty_step is None and whole(count) <= 0:
            empty_step = step
    if fill_step is None and empty_step is None:
        return None
    direction: Direction
    if empty_step is not None and (fill_step is None or empty_step <= fill_step):
        direction, first_step = "add_bikes", empty_step
    else:
        direction, first_step = "remove_bikes", fill_step or 0
    at_hour = 0 if bikes <= 0 or bikes >= docks else first_step - 1
    room = docks - bikes if direction == "add_bikes" else bikes
    best, lowest = 0, play(bikes, docks, usual, NO_MOVE).total
    for x in range(1, room + 1):
        lost = play(bikes, docks, usual, Move(direction, x, at_hour)).total
        if lost < lowest - _SAME:
            best, lowest = x, lost
    side = [riders.pickups if direction == "add_bikes" else riders.returns for riders in usual]
    return AveragesNeed(
        station_id=station_id,
        move=Move(direction, best, at_hour),
        riders_expected=sum(side),
        first_step=first_step,
    )


def averages_list(needs: Sequence[AveragesNeed], *, length: int) -> list[AveragesNeed]:
    """The first `length` candidates by riders expected, then the lower station id.

    The averages forecast is one number, not a range, so every candidate's chance
    is 1 and the spec's order (chance times riders expected) is riders expected.
    """
    return sorted(needs, key=lambda need: (-need.riders_expected, need.station_id))[:length]
