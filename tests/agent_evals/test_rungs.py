"""The averages rung, which code works out alone: its need for one station and its list."""

import decimal

import pytest

from velib.agent.evals import rungs
from velib.agent.evals.replay import HourRiders, Move
from velib.agent.evals.rungs import AveragesNeed, averages_list, averages_need
from velib.agent.job import needs

FILLING = (HourRiders(1, 4), HourRiders(0, 3), HourRiders(5, 0))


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


def test_the_averages_list_holds_every_need_above_0_most_riders_expected_first() -> None:
    def need(station_id: int, riders: float, bikes: int = 1) -> AveragesNeed:
        return AveragesNeed(station_id, Move("add_bikes", bikes, 0), riders, 1)

    found = averages_list(
        [need(3, 5.0), need(1, 9.0), need(2, 5.0), need(4, 1.0), need(5, 20.0, bikes=0)]
    )
    assert [n.station_id for n in found] == [1, 2, 3, 4]  # no cap; the need of 0 is left out


def test_the_averages_rung_runs_codes_own_work_out_on_a_flat_forecast(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Rung 1 is code's sizing with the usual flows in place of Timestral's: every one of
    the 21 levels is the usual value, the bike count is the count now plus the running sum
    of usual returns minus pick-ups, not clipped. It must call code's functions, not a copy.
    """
    calls: list[needs.StationNow] = []
    real = needs.work_out

    def spy(station: needs.StationNow, *, threshold: decimal.Decimal) -> needs.Need:
        calls.append(station)
        return real(station, threshold=threshold)

    monkeypatch.setattr(needs, "work_out", spy)
    usual = (HourRiders(1, 4), HourRiders(1, 4), HourRiders(1, 4))
    need = averages_need(7, bikes=14, docks=20, usual=usual)

    assert need == AveragesNeed(
        station_id=7, move=Move("remove_bikes", 3, 1), riders_expected=12.0, first_step=2
    )
    assert len(calls) == 1
    forecast = calls[0].forecast
    assert forecast is not None
    assert [set(step.values()) for step in forecast.bikes] == [{17.0}, {20.0}, {23.0}]
    assert [set(step.values()) for step in forecast.pickups] == [{1.0}] * 3
    assert (calls[0].bikes, calls[0].free_docks) == (14, 6)
    assert rungs.needs is needs
