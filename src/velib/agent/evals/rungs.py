"""The rungs code works out alone: the best move with hindsight, and the averages need list."""

import dataclasses
import decimal
from collections.abc import Sequence

from velib.agent import tables
from velib.agent.evals.replay import NO_MOVE, HourRiders, Move, play
from velib.agent.job import needs
from velib.agent.job.settings import job_settings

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
    of bikes up to `docks` and hour (0 to 2) is tried: a move is made at the start
    of an hour, as code's and the agent's are. The room is the room when the move
    is made, so a station full now can still take bikes later; a move bigger than
    that room is clipped by the replay and loses to the smaller one that fits. Of
    moves that tie, the fewest bikes wins, then the earliest hour, then adding. So
    a station where nothing helps gets no move. The move returned counts its time
    in hours.
    """
    best, lowest = NO_MOVE, play(start, docks, riders, NO_MOVE).total
    for bikes in range(1, docks + 1):
        for at_hour in range(len(riders) // per_hour):
            for direction in ("add_bikes", "remove_bikes"):
                lost = play(start, docks, riders, Move(direction, bikes, at_hour * per_hour)).total
                if lost < lowest - _SAME:
                    best, lowest = Move(direction, bikes, at_hour), lost
    return best


def averages_need(
    station_id: int, *, bikes: int, docks: int, usual: Sequence[HourRiders] | None
) -> AveragesNeed | None:
    """The averages rung's need for one station, or None when it is not a candidate.

    The spec's ladder: code's own steps (`needs.work_out`, unchanged) run on the usual
    pick-ups and returns in place of Timestral's. The forecast has all 21 levels equal
    to the usual value; the bike count is `bikes` plus the running sum of usual returns
    minus usual pick-ups, not clipped. So code's chance of full or empty is 1 or 0,
    its deadline and its sizing (`needs.bikes_needed`) are code's, and its riders
    expected are the usual returns over 3 steps when removing, pick-ups when adding.
    A station missing a usual value for any of the 3 hours is never a candidate.
    """
    if usual is None or len(usual) != needs.STEPS:
        return None
    count, counts = float(bikes), []
    for riders in usual:
        count += riders.returns - riders.pickups
        counts.append(count)

    def flat(values: Sequence[float]) -> list[dict[decimal.Decimal, float]]:
        return [dict.fromkeys(tables.KNOTS, value) for value in values]

    need = needs.work_out(
        needs.StationNow(
            station_id=station_id,
            bikes=bikes,
            free_docks=docks - bikes,
            forecast=needs.Forecast(
                bikes=flat(counts),
                pickups=flat([riders.pickups for riders in usual]),
                returns=flat([riders.returns for riders in usual]),
            ),
        ),
        threshold=job_settings().need_list.threshold,
    )
    if need.direction is None or need.by_when_step is None or need.first_step is None:
        return None
    return AveragesNeed(
        station_id=station_id,
        move=Move(need.direction, need.bikes_needed or 0, max(need.by_when_step - 1, 0)),
        riders_expected=need.riders_expected,
        first_step=need.first_step,
    )


def averages_list(needs: Sequence[AveragesNeed]) -> list[AveragesNeed]:
    """Every candidate that needs bikes, by riders expected, then the lower station id; no cap.

    The averages forecast is one number, not a range, so every candidate's chance
    is 1 and the spec's order (chance times riders expected) is riders expected.
    """
    moving = [need for need in needs if need.move.bikes > 0]
    return sorted(moving, key=lambda need: (-need.riders_expected, need.station_id))
