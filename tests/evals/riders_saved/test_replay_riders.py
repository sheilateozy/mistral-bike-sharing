"""The hourly replay's arithmetic, checked against examples worked out by hand."""

import pytest

from velib.evals.riders_saved.replay_riders import (
    NO_MOVE,
    HourRiders,
    Move,
    TurnedAway,
    hour_riders,
    play_slices,
)

# 8 bikes in 10 docks. Hour 1: 1 pick-up, 4 returns. Hour 2: 3 returns. Hour 3: 5 pick-ups.
FILLING = (HourRiders(1, 4), HourRiders(0, 3), HourRiders(5, 0))


def play(start: int, docks: int, riders: tuple[HourRiders, ...], *moves: Move) -> TurnedAway:
    """`play_slices` summed over the slices."""
    lost = play_slices(start, docks, riders, *moves)
    return TurnedAway(sum(one.no_bike for one in lost), sum(one.no_dock for one in lost))


def test_each_slice_gives_the_riders_it_turned_away() -> None:
    # 8 -> 11 (1 no dock) -> 13 (3 no dock) -> 5.
    assert play_slices(8, 10, FILLING, NO_MOVE) == [
        TurnedAway(0, 1),
        TurnedAway(0, 3),
        TurnedAway(0, 0),
    ]


def test_no_move_turns_away_the_returns_with_no_dock() -> None:
    # 8 -> 11 (1 no dock, back to 10) -> 13 (3 no dock, back to 10) -> 5.
    assert play(8, 10, FILLING, NO_MOVE) == TurnedAway(no_bike=0, no_dock=4)


def test_removing_bikes_now_makes_room_for_the_returns() -> None:
    # 8 - 3 = 5 -> 8 -> 11 (1 no dock) -> 5.
    assert play(8, 10, FILLING, Move("remove_bikes", 3, 0)) == TurnedAway(0, 1)
    # 8 - 4 = 4 -> 7 -> 10 -> 5: nobody turned away.
    assert play(8, 10, FILLING, Move("remove_bikes", 4, 0)) == TurnedAway(0, 0)


def test_a_move_at_a_later_hour_comes_too_late_for_the_first_hour() -> None:
    # Hour 1 from 8: 11, 1 no dock, 10. Then 10 - 4 = 6 -> 9 -> 4.
    assert play(8, 10, FILLING, Move("remove_bikes", 4, 1)) == TurnedAway(0, 1)


def test_a_move_never_takes_the_count_past_0_or_the_docks() -> None:
    # Add 9 to 8 of 10 docks: 10, not 17. Then 10 + 3 = 13 (3 no dock), 10 + 3 (3 no dock),
    # then 5. The extra 7 bikes never existed.
    assert play(8, 10, FILLING, Move("add_bikes", 9, 0)) == TurnedAway(0, 6)
    # Remove 20 from 2: 0, then the pick-up finds no bike.
    assert play(2, 10, (HourRiders(1, 0),), Move("remove_bikes", 20, 0)) == TurnedAway(1, 0)


def test_a_move_of_0_bikes_changes_nothing() -> None:
    for direction in ("add_bikes", "remove_bikes"):
        assert play(8, 10, FILLING, Move(direction, 0, 0)) == play(8, 10, FILLING, NO_MOVE)


def test_an_empty_station_turns_away_pick_ups_and_adding_bikes_serves_them() -> None:
    # 0 bikes: hour 1 has 3 pick-ups and 1 return, net -2 -> 2 no bike.
    riders = (HourRiders(3, 1), HourRiders(2, 2), HourRiders(1, 0))
    assert play(0, 12, riders, NO_MOVE) == TurnedAway(no_bike=3, no_dock=0)
    assert play(0, 12, riders, Move("add_bikes", 3, 0)) == TurnedAway(0, 0)


def test_hidden_riders_are_the_usual_rate_times_the_minutes_empty_or_full() -> None:
    # 2 pick-ups seen, 30 minutes empty at a usual 6 an hour: 2 + 3 = 5.
    # 1 return seen, 15 minutes full at a usual 4 an hour: 1 + 1 = 2.
    found = hour_riders(2, 1, 30, 15, 6.0, 4.0)
    assert (found.pickups, found.returns) == (pytest.approx(5.0), pytest.approx(2.0))


def test_no_usual_rate_adds_no_hidden_riders() -> None:
    assert hour_riders(2, 1, 30, 15, None, None) == HourRiders(2, 1)


def test_several_moves_apply_each_at_its_own_hour() -> None:
    # 8 of 10: remove 2 now (6 -> 9), remove 2 at hour 1 (7 -> 10), nothing lost; then 5.
    moves = (Move("remove_bikes", 2, 0), Move("remove_bikes", 2, 1))
    assert play(8, 10, FILLING, *moves) == TurnedAway(0, 0)
