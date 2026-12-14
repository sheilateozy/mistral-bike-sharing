"""The ladder's rungs that code works out alone: hindsight's best move and the averages need list."""

from velib.agent.evals.replay import HourRiders, Move
from velib.agent.evals.rungs import AveragesNeed, averages_list, averages_need, hindsight

FILLING = (HourRiders(1, 4), HourRiders(0, 3), HourRiders(5, 0))


def test_hindsight_finds_the_fewest_bikes_that_turn_away_the_fewest_riders() -> None:
    # From 8 of 10: removing 4 now turns nobody away; removing 5 does too, but 4 is fewer.
    assert hindsight(8, 10, FILLING) == Move("remove_bikes", 4, 0)


def test_hindsight_can_choose_a_later_hour() -> None:
    # 5 of 10. Hour 1: 5 pick-ups (to 0). Hour 2: 8 returns (to 8). Hour 3: 6 returns (14, 4 no dock).
    # Removing now empties the station in hour 1; removing 4 at the start of hour 3 loses nobody.
    riders = (HourRiders(5, 0), HourRiders(0, 8), HourRiders(0, 6))
    assert hindsight(5, 10, riders) == Move("remove_bikes", 4, 2)


def test_hindsight_moves_nothing_when_nobody_is_turned_away() -> None:
    assert hindsight(5, 10, (HourRiders(1, 1),) * 3) == Move(None, 0, 0)


def test_averages_flag_a_station_whose_usual_flows_fill_it() -> None:
    # 14 of 20, usual +3 an hour: 17, then 20 (full) at step 2, so the deadline is the
    # start of step 2 (hour 1). Without a move step 3 reaches 23: 3 no dock. Removing 3
    # at hour 1 gives 17, 17, 20: nobody lost, and 2 would lose 1.
    usual = (HourRiders(1, 4), HourRiders(1, 4), HourRiders(1, 4))
    need = averages_need(7, bikes=14, docks=20, usual=usual)
    assert need == AveragesNeed(
        station_id=7, move=Move("remove_bikes", 3, 1), riders_expected=12.0, first_step=2
    )


def test_averages_say_now_for_a_station_already_empty() -> None:
    usual = (HourRiders(2, 0), HourRiders(2, 0), HourRiders(2, 0))
    need = averages_need(7, bikes=0, docks=20, usual=usual)
    assert need is not None
    assert need.move == Move("add_bikes", 6, 0)
    assert need.riders_expected == 6.0


def test_averages_do_not_flag_a_calm_station_or_one_with_no_usual() -> None:
    assert averages_need(7, bikes=10, docks=20, usual=(HourRiders(1, 1),) * 3) is None
    assert averages_need(7, bikes=0, docks=20, usual=None) is None


def test_the_averages_list_puts_the_most_riders_expected_first_then_the_lower_id() -> None:
    def need(station_id: int, riders: float) -> AveragesNeed:
        return AveragesNeed(station_id, Move("add_bikes", 1, 0), riders, 1)

    found = averages_list([need(3, 5.0), need(1, 9.0), need(2, 5.0), need(4, 1.0)], length=3)
    assert [n.station_id for n in found] == [1, 2, 3]
