"""The need list, by code: the fill-or-empty test, direction, deadline, sizing and the sort."""

import decimal

import pytest

from velib.agent import tables
from velib.agent.job.choosing import needs

D = decimal.Decimal


def levels(value_at: dict[str, float] | float) -> dict[decimal.Decimal, float]:
    """All 21 levels: one flat value, or a few levels set and the rest linear between them."""
    if isinstance(value_at, (int, float)):
        return dict.fromkeys(tables.KNOTS, float(value_at))
    known = sorted((D(level), value) for level, value in value_at.items())
    out = {}
    for knot in tables.KNOTS:
        below = max((k for k in known if k[0] <= knot), default=known[0])
        above = min((k for k in known if k[0] >= knot), default=known[-1])
        if above[0] == below[0]:
            out[knot] = below[1]
        else:
            share = float((knot - below[0]) / (above[0] - below[0]))
            out[knot] = below[1] + share * (above[1] - below[1])
    return out


def station(
    station_id: int = 1,
    *,
    bikes: int | None = 10,
    free: int | None = 10,
    counts: list[dict[str, float] | float] | None = None,
    pickups: list[float] | None = None,
    returns: list[float] | None = None,
) -> needs.StationNow:
    """One station at the clock, with flows given at the middle level only (flat)."""
    counts = counts if counts is not None else [10.0, 10.0, 10.0]
    forecast = needs.Forecast(
        bikes=[levels(c) for c in counts],
        pickups=[levels(p) for p in (pickups or [1.0, 1.0, 1.0])],
        returns=[levels(r) for r in (returns or [1.0, 1.0, 1.0])],
    )
    return needs.StationNow(station_id=station_id, bikes=bikes, free_docks=free, forecast=forecast)


def test_whole_rounds_half_up() -> None:
    assert needs.whole(19.5) == 20
    assert needs.whole(0.49) == 0
    assert needs.whole(2.5) == 3


def test_the_spec_example_could_fill_at_step_2() -> None:
    # 20 docks, threshold 5%: at step 2 the count at level 0.95 is 19.7 -> 20, full.
    s = station(
        bikes=12,
        free=8,
        counts=[
            {"0.01": 10, "0.95": 18, "0.99": 18.4},
            {"0.01": 10, "0.95": 19.7, "0.99": 19.9},
            12.0,
        ],
    )
    need = needs.work_out(s, threshold=D("0.05"))
    assert need.could_fill
    assert not need.could_empty
    assert need.direction == "remove_bikes"
    assert need.first_step == 2


def test_threshold_one_percent_reads_levels_099_and_001() -> None:
    s = station(bikes=5, free=15, counts=[{"0.01": 0.4, "0.05": 1.0, "0.99": 9.0}, 6.0, 6.0])
    assert needs.work_out(s, threshold=D("0.01")).could_empty
    assert not needs.work_out(s, threshold=D("0.05")).could_empty


def test_a_count_above_the_docks_counts_as_full() -> None:
    s = station(bikes=18, free=2, counts=[{"0.01": 15, "0.99": 23.0}, 19.0, 19.0])
    assert needs.work_out(s, threshold=D("0.01")).could_fill


def test_chances_follow_the_spec() -> None:
    # Full from level 0.80 up at step 1; empty up to level 0.10 at step 3.
    s = station(
        bikes=10,
        free=10,
        counts=[
            {"0.01": 12, "0.75": 19.4, "0.80": 19.6, "0.99": 22},
            10.0,
            {"0.01": 0.0, "0.10": 0.4, "0.15": 0.6, "0.99": 8},
        ],
    )
    need = needs.work_out(s, threshold=D("0.01"))
    assert need.chance_full == pytest.approx(0.20)
    assert need.chance_empty == pytest.approx(0.10)
    assert need.steps[0].chance_full == pytest.approx(0.20)
    assert need.steps[2].chance_empty == pytest.approx(0.10)
    assert need.steps[1].chance_full == 0
    assert need.steps[1].chance_empty == 0
    # Both sides pass at 1%: the higher chance wins.
    assert need.direction == "remove_bikes"


def test_direction_tie_goes_to_the_earlier_deadline_then_add() -> None:
    s = station(
        bikes=10,
        free=10,
        counts=[
            10.0,
            {"0.01": 0.0, "0.10": 0.4, "0.15": 0.6, "0.99": 8},
            {"0.01": 12, "0.85": 19.4, "0.90": 19.6, "0.99": 22},
        ],
    )
    need = needs.work_out(s, threshold=D("0.01"))
    assert need.chance_full == pytest.approx(0.10)
    assert need.chance_empty == pytest.approx(0.10)
    assert need.direction == "add_bikes"
    assert need.first_step == 2


def test_not_a_candidate() -> None:
    need = needs.work_out(station(), threshold=D("0.01"))
    assert not need.candidate
    assert need.direction is None
    assert need.bikes_needed is None


def test_deadline_now_when_already_full_or_empty_else_start_of_first_step() -> None:
    full_now = station(bikes=20, free=0, counts=[19.0, 20.0, 20.0])
    assert needs.work_out(full_now, threshold=D("0.01")).by_when_step == 0
    empty_now = station(bikes=0, free=20, counts=[0.0, 0.0, 0.0])
    assert needs.work_out(empty_now, threshold=D("0.01")).by_when_step == 0
    later = station(bikes=10, free=10, counts=[10.0, 10.0, {"0.01": 15, "0.99": 20.0}])
    need = needs.work_out(later, threshold=D("0.01"))
    assert need.first_step == 3
    assert need.by_when_step == 3


def test_sizing_keeps_the_smallest_x_with_the_fewest_turned_away() -> None:
    # 20 docks, 15 bikes. 6 returns and 1 pick-up each hour: +5 an hour. Full at step 1.
    s = station(
        bikes=15,
        free=5,
        counts=[{"0.01": 17, "0.99": 20}, 20.0, 20.0],
        pickups=[1.0, 1.0, 1.0],
        returns=[6.0, 6.0, 6.0],
    )
    need = needs.work_out(s, threshold=D("0.01"))
    assert need.direction == "remove_bikes"
    assert need.by_when_step == 1
    # Removing x before step 1: count 15-x, then +5 three times. Nobody turned away
    # once 15 - x + 15 <= 20, so x = 10 is the smallest with zero.
    assert need.bikes_needed == 10
    assert need.riders_expected == pytest.approx(18.0)


def test_the_level_weights_are_the_spec_s_and_add_up_to_one() -> None:
    weights = needs.LEVEL_WEIGHTS
    assert list(weights) == list(tables.KNOTS)
    assert sum(weights.values()) == 1
    ends, near_ends = (D("0.01"), D("0.99")), (D("0.05"), D("0.95"))
    assert all(weights[level] == D("0.03") for level in ends)
    assert all(weights[level] == D("0.045") for level in near_ends)
    assert all(weights[k] == D("0.05") for k in tables.KNOTS if k not in ends + near_ends)


def test_sizing_plays_the_weighted_average_of_the_levels_not_the_middle() -> None:
    # Returns are 3 at every level but 0.99, which is 103: the average is 3 + 0.03 x 100 = 6.
    # On the average, +5 an hour from 15 bikes in 20 docks needs 10 removed; on the middle
    # (+2 an hour) 1 would do.
    lopsided = {**levels(3.0), D("0.99"): 103.0}
    s = station(bikes=15, free=5, counts=[{"0.01": 17, "0.99": 20}, 20.0, 20.0])
    assert s.forecast is not None
    forecast = s.forecast.model_copy(update={"returns": [lopsided] * 3})
    need = needs.work_out(s.model_copy(update={"forecast": forecast}), threshold=D("0.01"))
    assert need.bikes_needed == 10
    assert need.returns_average == pytest.approx([6.0, 6.0, 6.0])
    assert need.pickups_average == pytest.approx([1.0, 1.0, 1.0])
    # Riders expected stays at the middle level: 3 returns in each of the 3 hours.
    assert need.riders_expected == pytest.approx(9.0)


def test_sizing_applies_the_change_at_the_start_of_the_deadline_hour() -> None:
    # Empties only at step 3: the change lands before step 3, after two hours of flows.
    s = station(
        bikes=6,
        free=14,
        counts=[4.0, 2.0, {"0.01": 0.0, "0.99": 3.0}],
        pickups=[2.0, 2.0, 5.0],
        returns=[0.0, 0.0, 0.0],
    )
    need = needs.work_out(s, threshold=D("0.01"))
    assert need.direction == "add_bikes"
    assert need.by_when_step == 3
    # Count 6 -> 4 -> 2, then +x, then -5: x = 3 is the smallest with nobody turned away.
    assert need.bikes_needed == 3
    assert need.riders_expected == pytest.approx(9.0)


def test_sizing_can_be_zero() -> None:
    s = station(
        bikes=10,
        free=10,
        counts=[{"0.01": 5, "0.99": 20}, 10.0, 10.0],
        pickups=[1.0, 1.0, 1.0],
        returns=[1.0, 1.0, 1.0],
    )
    need = needs.work_out(s, threshold=D("0.01"))
    assert need.candidate
    assert need.bikes_needed == 0


def test_no_reading_and_no_forecast() -> None:
    assert needs.work_out(station(bikes=None), threshold=D("0.01")).skipped == "no_reading"
    assert needs.work_out(station(free=None), threshold=D("0.01")).skipped == "no_reading"
    no_forecast = needs.StationNow(station_id=1, bikes=3, free_docks=4, forecast=None)
    assert needs.work_out(no_forecast, threshold=D("0.01")).skipped == "no_forecast"


def _filling(station_id: int, top: float, returns: float) -> needs.StationNow:
    """A station that may fill at step 1: chance 0.15 with `top` 19.6, 0.10 with 19.4.

    18 bikes in 20 docks, `returns` an hour and no pick-ups: it overflows, so bikes are needed.
    """
    return station(
        station_id,
        bikes=18,
        free=2,
        counts=[{"0.01": 12, "0.50": 15, "0.80": 19.0, "0.85": top, "0.99": 22}, 15.0, 15.0],
        pickups=[0.0] * 3,
        returns=[returns] * 3,
    )


def test_need_list_by_chance_alone_sorts_by_chance_then_riders_then_id() -> None:
    stations = [
        _filling(7, 19.6, 1.0),  # chance 0.15
        _filling(3, 19.6, 1.0),  # chance 0.15, same riders, lower id
        _filling(5, 19.6, 4.0),  # chance 0.15, more riders
        _filling(9, 19.4, 1.0),  # chance 0.10
        _filling(2, 19.4, 1.0),
        _filling(4, 19.4, 1.0),
        station(8),  # not a candidate
    ]
    worked = [needs.work_out(s, threshold=D("0.01")) for s in stations]
    listed = needs.need_list(worked, order="chance")
    assert [need.station_id for need in listed] == [5, 3, 7, 2, 4, 9]


def test_need_list_sorts_by_chance_times_riders_then_chance_then_id() -> None:
    stations = [
        _filling(7, 19.6, 1.0),  # 0.15 x 3 = 0.45
        _filling(5, 19.6, 4.0),  # 0.15 x 12 = 1.8
        _filling(9, 19.4, 4.0),  # 0.10 x 12 = 1.2: beats a higher chance with fewer riders
        _filling(6, 19.4, 6.0),  # 0.10 x 18 = 1.8: ties with 5, which has the higher chance
        _filling(2, 19.6, 1.0),  # 0.45, ties with 7 on both: the lower id first
        _filling(4, 19.4, 1.0),  # 0.10 x 3 = 0.3: sixth, and still listed
        station(8),  # not a candidate
    ]
    worked = [needs.work_out(s, threshold=D("0.01")) for s in stations]
    listed = needs.need_list(worked, order="chance_times_riders")
    assert [need.station_id for need in listed] == [5, 6, 9, 2, 7, 4]
    assert [need.chance * need.riders_expected for need in listed] == pytest.approx(
        [1.8, 1.8, 1.2, 0.45, 0.45, 0.3]
    )


def test_the_need_list_is_every_candidate_that_needs_bikes_with_no_limit() -> None:
    eight = [_filling(station_id, 19.6, 2.0) for station_id in range(1, 9)]
    # A candidate whose sizing finds no bikes that help: as many pick-ups as returns.
    balanced = station(9, counts=[{"0.01": 5, "0.99": 20}, 10.0, 10.0])
    worked = [needs.work_out(s, threshold=D("0.01")) for s in [*eight, balanced]]
    assert worked[-1].candidate
    assert worked[-1].bikes_needed == 0

    listed = needs.need_list(worked, order="chance_times_riders")

    assert [need.station_id for need in listed] == list(range(1, 9))


def test_an_hour_with_no_station_that_needs_bikes_has_an_empty_list() -> None:
    quiet = [station(1), station(2, counts=[{"0.01": 5, "0.99": 20}, 10.0, 10.0])]
    worked = [needs.work_out(s, threshold=D("0.01")) for s in quiet]

    assert needs.need_list(worked, order="chance_times_riders") == []
