"""The anomaly trigger, by code: trips over the last three hours against the range made at t-3."""

import decimal

import pytest

from velib.agent import tables
from velib.agent.job.choose_stations import abnormal_trips

D = decimal.Decimal


def flat(value: float, low: float | None = None, high: float | None = None) -> dict[D, float]:
    """21 levels: `value` everywhere, with 0.05 and 0.95 set apart when given."""
    levels = dict.fromkeys(tables.KNOTS, value)
    if low is not None:
        levels[D("0.05")] = low
        levels[D("0.01")] = low
    if high is not None:
        levels[D("0.95")] = high
        levels[D("0.99")] = high
    return levels


def window(
    pickups: list[int | None],
    returns: list[int | None],
    *,
    p_mid: float = 2.0,
    r_mid: float = 2.0,
    p_low: float = 0.5,
    r_low: float = 0.5,
    p_high: float = 4.0,
    r_high: float = 4.0,
) -> abnormal_trips.Window:
    """Three hours of real trips and a forecast whose levels are the same at every step."""
    return abnormal_trips.Window(
        hours=[
            abnormal_trips.HourTrips(pickups=p, returns=r)
            for p, r in zip(pickups, returns, strict=True)
        ],
        forecast=abnormal_trips.TripsForecast(
            pickups=[flat(p_mid, p_low, p_high)] * 3, returns=[flat(r_mid, r_low, r_high)] * 3
        ),
    )


def test_ordinary_hours_do_not_fire() -> None:
    reading = abnormal_trips.read(window([2, 2, 2], [2, 2, 2]))
    assert reading.kind is None
    assert reading.trips_real == 12
    assert reading.trips_bottom == pytest.approx(3.0)
    assert reading.trips_middle == pytest.approx(12.0)
    assert reading.trips_top == pytest.approx(24.0)
    assert reading.pickups_real == 6
    assert reading.pickups_top == pytest.approx(12.0)


def test_gone_quiet_at_or_below_the_bottom_with_a_middle_of_three_or_more() -> None:
    # Bottom = 3 x (0.5 + 0.5) = 3; real trips 3 is at the bottom.
    assert abnormal_trips.read(window([1, 0, 0], [1, 1, 0])).kind == "quiet"
    assert abnormal_trips.read(window([1, 1, 0], [1, 1, 0])).kind is None


def test_gone_quiet_needs_a_middle_of_three_trips() -> None:
    quiet_night = window([0, 0, 0], [0, 0, 0], p_mid=0.4, r_mid=0.5, p_low=0, r_low=0)
    assert abnormal_trips.read(quiet_night).kind is None  # middle 2.7
    busier = window([0, 0, 0], [0, 0, 0], p_mid=0.5, r_mid=0.5, p_low=0, r_low=0)
    assert abnormal_trips.read(busier).kind == "quiet"  # middle 3.0


def test_surge_on_pickups_alone_above_the_top() -> None:
    # Top of pick-ups = 3 x 4 = 12. Returns are left out.
    assert abnormal_trips.read(window([5, 4, 4], [0, 0, 0])).kind == "surge"
    assert abnormal_trips.read(window([4, 4, 4], [9, 9, 9])).kind is None


def test_surge_needs_a_middle_of_three_pickups() -> None:
    small = window([3, 0, 0], [0, 0, 0], p_mid=0.9, p_low=0, p_high=0.9, r_mid=3)
    assert abnormal_trips.read(small).kind is None  # middle pick-ups 2.7
    enough = window([4, 0, 0], [0, 0, 0], p_mid=1.0, p_low=0, p_high=1.0, r_mid=3)
    assert abnormal_trips.read(enough).kind == "surge"  # middle 3.0, real 4 > top 3


def test_a_missing_row_or_count_skips_the_station() -> None:
    missing_row = abnormal_trips.Window(
        hours=[None, abnormal_trips.HourTrips(pickups=1, returns=1)] * 1
        + [abnormal_trips.HourTrips(pickups=1, returns=1)],
        forecast=window([1, 1, 1], [1, 1, 1]).forecast,
    )
    assert abnormal_trips.read(missing_row).skipped
    assert abnormal_trips.read(window([1, None, 1], [1, 1, 1])).skipped
    no_forecast = abnormal_trips.Window(hours=window([1, 1, 1], [1, 1, 1]).hours, forecast=None)
    assert abnormal_trips.read(no_forecast).skipped
    assert abnormal_trips.read(no_forecast).kind is None


def test_only_the_first_hour_it_fires_is_sent() -> None:
    fired = abnormal_trips.read(window([1, 0, 0], [1, 1, 0]))
    calm = abnormal_trips.read(window([2, 2, 2], [2, 2, 2]))
    skipped = abnormal_trips.read(abnormal_trips.Window(hours=[None, None, None], forecast=None))
    assert abnormal_trips.outcome(fired, before=calm) == "sent"
    assert abnormal_trips.outcome(fired, before=skipped) == "sent"
    assert (
        abnormal_trips.outcome(fired, before=abnormal_trips.read(window([5, 4, 4], [0, 0, 0])))
        == "held_back"
    )
    assert abnormal_trips.outcome(calm, before=fired) is None


def test_a_station_both_quiet_and_surging_is_read_as_a_surge() -> None:
    # Pick-ups 15 beat their top (3 x 4 = 12), while trips 15 sit below their bottom
    # (3 x (5 + 1) = 18): a crowd took the bikes and no one brought any back.
    both = window([5, 5, 5], [0, 0, 0], p_low=5.0, r_low=1.0, p_mid=4.5, p_high=4.0)
    reading = abnormal_trips.read(both)
    assert reading.trips_real <= reading.trips_bottom
    assert reading.kind == "surge"
