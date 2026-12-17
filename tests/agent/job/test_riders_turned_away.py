"""The need list, by code: who would be turned away if no bikes move, and the order."""

import decimal

import pytest

from velib.agent import tables
from velib.agent.job.choose_stations import riders_turned_away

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
) -> riders_turned_away.StationNow:
    """One station at the clock, with flows given at the middle level only (flat)."""
    counts = counts if counts is not None else [10.0, 10.0, 10.0]
    forecast = riders_turned_away.Forecast(
        bikes=[levels(c) for c in counts],
        pickups=[levels(p) for p in (pickups or [1.0, 1.0, 1.0])],
        returns=[levels(r) for r in (returns or [1.0, 1.0, 1.0])],
    )
    return riders_turned_away.StationNow(
        station_id=station_id, bikes=bikes, free_docks=free, forecast=forecast
    )


def test_whole_rounds_half_up() -> None:
    assert riders_turned_away.whole(19.5) == 20
    assert riders_turned_away.whole(0.49) == 0
    assert riders_turned_away.whole(2.5) == 3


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
    need = riders_turned_away.work_out(s)
    assert need.steps[0].chance_full == pytest.approx(0.20)
    assert need.steps[2].chance_empty == pytest.approx(0.10)
    assert need.steps[1].chance_full == 0
    assert need.steps[1].chance_empty == 0


def test_the_level_weights_are_the_spec_s_and_add_up_to_one() -> None:
    weights = riders_turned_away.LEVEL_WEIGHTS
    assert list(weights) == list(tables.KNOTS)
    assert sum(weights.values()) == 1
    ends, near_ends = (D("0.01"), D("0.99")), (D("0.05"), D("0.95"))
    assert all(weights[level] == D("0.03") for level in ends)
    assert all(weights[level] == D("0.045") for level in near_ends)
    assert all(weights[k] == D("0.05") for k in tables.KNOTS if k not in ends + near_ends)


def test_riders_turned_away_are_played_hour_by_hour_with_no_move() -> None:
    # 15 bikes in 20 docks, +5 an hour: 20, then 5 with no dock, then 5 more.
    assert riders_turned_away.turned_away(15, 20, pickups=[1.0] * 3, returns=[6.0] * 3) == 10
    # 4 bikes, -3 an hour: 1, then 2 with no bike, then 3 more.
    assert riders_turned_away.turned_away(4, 20, pickups=[3.0] * 3, returns=[0.0] * 3) == 5
    # The count starts each hour inside the docks: after 5 turned away at 20, 4 leave and fit.
    assert (
        riders_turned_away.turned_away(15, 20, pickups=[0.0, 4.0, 0.0], returns=[10.0, 0.0, 4.0])
        == 5
    )


def test_the_need_plays_the_weighted_average_of_the_levels_not_the_middle() -> None:
    # Returns are 3 at every level but 0.99, which is 103: the average is 3 + 0.03 x 100 = 6.
    # On the average, +5 an hour from 15 bikes in 20 docks turns 10 away; on the middle
    # (+2 an hour) 1 would be.
    lopsided = {**levels(3.0), D("0.99"): 103.0}
    s = station(bikes=15, free=5, counts=[{"0.01": 17, "0.99": 20}, 20.0, 20.0])
    assert s.forecast is not None
    forecast = s.forecast.model_copy(update={"returns": [lopsided] * 3})
    need = riders_turned_away.work_out(s.model_copy(update={"forecast": forecast}))
    assert need.turned_away == pytest.approx(10.0)
    assert need.returns_average == pytest.approx([6.0, 6.0, 6.0])
    assert need.pickups_average == pytest.approx([1.0, 1.0, 1.0])


def test_no_reading_and_no_forecast() -> None:
    assert riders_turned_away.work_out(station(bikes=None)).skipped == "no_reading"
    assert riders_turned_away.work_out(station(free=None)).skipped == "no_reading"
    no_forecast = riders_turned_away.StationNow(station_id=1, bikes=3, free_docks=4, forecast=None)
    assert riders_turned_away.work_out(no_forecast).skipped == "no_forecast"


def test_a_count_above_the_docks_counts_as_full() -> None:
    s = station(bikes=18, free=2, counts=[{"0.01": 15, "0.99": 23.0}, 19.0, 19.0])
    assert riders_turned_away.work_out(s).steps[0].chance_full > 0


def _filling(station_id: int, returns: float) -> riders_turned_away.StationNow:
    """18 bikes in 20 docks, `returns` an hour and no pick-ups: 3 x returns - 2 turned away."""
    return station(station_id, bikes=18, free=2, pickups=[0.0] * 3, returns=[returns] * 3)


def test_the_list_is_every_station_that_turns_enough_riders_away_the_most_first() -> None:
    stations = [
        _filling(7, 2.0),  # 4 turned away
        _filling(3, 2.0),  # 4 as well: the lower id first
        _filling(5, 5.0),  # 13
        _filling(9, 1.0),  # exactly 1: enough
        _filling(2, 0.9),  # 0.7: not enough
        station(8),  # nobody
        station(6, bikes=None),  # not known
    ]
    listed = riders_turned_away.need_list(
        [riders_turned_away.work_out(s) for s in stations], min_turned_away=1.0
    )
    assert [(need.station_id, round(need.turned_away)) for need in listed] == [
        (5, 13),
        (3, 4),
        (7, 4),
        (9, 1),
    ]


def test_the_list_has_no_limit_and_a_quiet_hour_has_none() -> None:
    ten = [riders_turned_away.work_out(_filling(station_id, 2.0)) for station_id in range(1, 11)]
    assert len(riders_turned_away.need_list(ten, min_turned_away=1.0)) == 10
    assert (
        riders_turned_away.need_list([riders_turned_away.work_out(station(1))], min_turned_away=1.0)
        == []
    )
