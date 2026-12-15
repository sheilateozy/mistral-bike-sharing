"""The observed-only score: real troubles and stuck minutes, no rider estimate.

The clocks are 06:00 to 12:00 UTC on 2 Dec (Paris 07:00 to 13:00). An hour is named
by its END, so the hour starting at clock h is `hours[(station, h + 1h)]`.
"""

import dataclasses
import datetime

import pytest

from tests.agent_rows import utc
from velib.agent.evals import observed, stats
from velib.agent.evals.observed import Hour, Listed, Trouble

A, B = 1, 2
CLOCKS = [utc(12, 2, hour) for hour in range(6, 13)]
HOUR = datetime.timedelta(hours=1)
DAY = datetime.date(2026, 12, 2)


def _quiet(*stations: int) -> dict[tuple[int, datetime.datetime], Hour]:
    """Every hour from 06:00 to 16:00 seen and never stuck."""
    return {
        (station, utc(12, 2, hour)): Hour(empty=0, full=0, truck_in=0, truck_out=0)
        for station in stations
        for hour in range(6, 17)
    }


def test_a_trouble_is_5_minutes_stuck_straight_after_an_hour_of_fewer_than_5() -> None:
    hours = _quiet(A, B)
    # A, empty: 4 minutes in the hour starting 09:00, then 6 in the one starting 10:00.
    hours[A, utc(12, 2, 10)] = Hour(empty=4, full=0, truck_in=0, truck_out=0)
    hours[A, utc(12, 2, 11)] = Hour(empty=6, full=0, truck_in=0, truck_out=0)
    # B, full: 9 minutes every hour from 05:00 on is no new trouble; it was already stuck.
    for end in range(6, 17):
        hours[B, utc(12, 2, end)] = Hour(empty=0, full=9, truck_in=0, truck_out=0)
    # B, empty at 07:00: but 05:00 and 06:00 aren't clocks, so it has no 3 clocks before.
    hours[B, utc(12, 2, 8)] = Hour(empty=30, full=9, truck_in=0, truck_out=0)
    assert observed.troubles(hours, [A, B], CLOCKS) == [Trouble(A, "add_bikes", utc(12, 2, 10))]


def test_a_trouble_needs_both_hours_fit_to_score() -> None:
    hours = _quiet(A)
    hours[A, utc(12, 2, 11)] = Hour(empty=6, full=0, truck_in=0, truck_out=0)
    del hours[A, utc(12, 2, 10)]  # the hour before wasn't fit to score
    assert observed.troubles(hours, [A], CLOCKS) == []


def test_only_needs_above_0_are_flags_and_matching_cuts_both_lists_by_their_own_order() -> None:
    lists = {
        CLOCKS[0]: [Listed(A, "add_bikes", 0), Listed(B, "remove_bikes", 3)],
        CLOCKS[1]: [Listed(B, "add_bikes", 2), Listed(A, "add_bikes", 1)],
    }
    other = {CLOCKS[0]: [Listed(A, "add_bikes", 4)], CLOCKS[1]: []}
    flagged = observed.flags(lists)
    assert flagged == {
        CLOCKS[0]: [Listed(B, "remove_bikes", 3)],
        CLOCKS[1]: [Listed(B, "add_bikes", 2), Listed(A, "add_bikes", 1)],
    }
    assert observed.flags(lists, need_above_0=False)[CLOCKS[0]] == lists[CLOCKS[0]]
    assert observed.matched(flagged, observed.flags(other)) == (
        {CLOCKS[0]: [Listed(B, "remove_bikes", 3)], CLOCKS[1]: []},
        {CLOCKS[0]: [Listed(A, "add_bikes", 4)], CLOCKS[1]: []},
    )


def _world() -> tuple[dict[tuple[int, datetime.datetime], Hour], list[Trouble]]:
    """A goes empty in the hour starting 10:00 (8 minutes), after 0 minutes."""
    hours = _quiet(A, B)
    hours[A, utc(12, 2, 11)] = Hour(empty=8, full=0, truck_in=0, truck_out=0)
    return hours, observed.troubles(hours, [A, B], CLOCKS)


def test_a_trouble_is_caught_by_a_matching_flag_in_its_3_clocks_with_the_earliest_lead() -> None:
    hours, found = _world()
    assert found == [Trouble(A, "add_bikes", utc(12, 2, 10))]
    early = {utc(12, 2, 8): [Listed(A, "add_bikes", 2)], utc(12, 2, 9): [Listed(A, "add_bikes", 2)]}
    late = {utc(12, 2, 10): [Listed(A, "add_bikes", 2)]}
    too_early = {utc(12, 2, 7): [Listed(A, "add_bikes", 2)]}
    wrong_way = {utc(12, 2, 9): [Listed(A, "remove_bikes", 2)]}
    count = lambda flagged: observed.count(flagged, hours, [A, B], CLOCKS, found)[DAY]
    assert (count(early).caught, count(early).leads) == (1, [2])
    assert (count(late).caught, count(late).leads, count(late).caught_ahead) == (1, [0], 0)
    assert count(early).caught_ahead == 1
    assert count(too_early).caught == count(wrong_way).caught == 0
    assert count(early).troubles == 1


def test_a_flag_is_false_with_fewer_than_5_minutes_on_its_side_unless_a_van_helped() -> None:
    hours = _quiet(A, B)
    # After the 06:00 clock: A has 4 minutes empty and 20 full; B 5 minutes full.
    hours[A, utc(12, 2, 7)] = Hour(empty=4, full=20, truck_in=0, truck_out=0)
    hours[B, utc(12, 2, 9)] = Hour(empty=0, full=5, truck_in=0, truck_out=0)
    flagged = {CLOCKS[0]: [Listed(A, "add_bikes", 3), Listed(B, "remove_bikes", 2)]}
    day = observed.count(flagged, hours, [A, B], CLOCKS, [])[DAY]
    assert (day.flags, day.flags_true, day.flags_false, day.flags_van) == (2, 1, 1, 0)
    # The same, with a van that brought bikes to A inside its 3 hours: counted apart.
    hours[A, utc(12, 2, 8)] = Hour(empty=0, full=0, truck_in=6, truck_out=0)
    day = observed.count(flagged, hours, [A, B], CLOCKS, [])[DAY]
    assert (day.flags_true, day.flags_false, day.flags_van) == (1, 0, 1)
    # A flag whose 3 hours aren't all fit to score isn't scored at all.
    del hours[B, utc(12, 2, 8)]
    day = observed.count(flagged, hours, [A, B], CLOCKS, [])[DAY]
    assert (day.flags, day.flags_unscored) == (1, 1)


def test_the_stuck_share_counts_minutes_on_the_flagged_side_at_flagged_stations() -> None:
    hours = _quiet(A, B)
    # The 3 hours after 06:00: A 10 minutes empty and 7 full, B 3 minutes full.
    hours[A, utc(12, 2, 7)] = Hour(empty=10, full=7, truck_in=0, truck_out=0)
    hours[B, utc(12, 2, 8)] = Hour(empty=0, full=3, truck_in=0, truck_out=0)
    flagged = {CLOCKS[0]: [Listed(A, "add_bikes", 1)]}
    day = observed.count(flagged, hours, [A, B], CLOCKS[:1], [])[DAY]
    assert (day.stuck_minutes, day.stuck_listed, day.clocks) == (20, 10, 1)


def test_the_summary_gives_shares_with_day_ranges_and_a_paired_difference() -> None:
    days = {
        datetime.date(2026, 11, 20 + n): observed.DayCounts(
            troubles=4, caught=n % 4, caught_ahead=n % 2, leads=[1] * (n % 4), flags=5,
            flags_true=2, flags_false=3, flags_van=0, flags_unscored=0, clocks=24,
            stuck_minutes=100, stuck_listed=10 * (n % 3),
        )
        for n in range(8)
    }  # fmt: skip
    summary = observed.summarise(days)
    assert summary["catch_rate"]["value"] == pytest.approx(12 / 32)
    assert summary["precision"]["value"] == pytest.approx(16 / 40)
    assert summary["false_flags_per_clock"]["value"] == pytest.approx(24 / 192)
    assert summary["median_lead_hours"] == 1
    low, high = summary["catch_rate"]["low"], summary["catch_rate"]["high"]
    assert low < 12 / 32 < high
    same = observed.paired(days, days)
    assert same["catch_rate"] == {
        "difference": 0.0, "low": 0.0, "high": 0.0, "days_higher": 0, "days_lower": 0,
    }  # fmt: skip
    fewer = {day: dataclasses.replace(counts, caught=0) for day, counts in days.items()}
    gap = observed.paired(days, fewer)["catch_rate"]
    assert gap["difference"] == pytest.approx(12 / 32)
    assert gap["days_higher"] == 6  # the days with n % 4 > 0
    assert gap["low"] > 0


def test_day_resampling_is_seeded_and_needs_5_days() -> None:
    values = [1.0, 2.0, 3.0, 4.0, 5.0, 6.0]
    mean = lambda picked: sum(picked) / len(picked)
    assert stats.resampled_range(values, mean) == stats.resampled_range(values, mean)
    low, high = stats.resampled_range(values, mean) or (0, 0)
    assert 1.0 < low < 3.5 < high < 6.0
    assert stats.resampled_range(values[:4], mean) is None
    assert stats.resampled_range(values[:5], mean) is not None  # exactly 5 days give a range


def test_the_5_minute_boundary_holds_on_both_sides() -> None:
    hours = _quiet(A, B)
    # A: 4 minutes then exactly 5 is a trouble. B: exactly 5 then 6 is not.
    hours[A, utc(12, 2, 10)] = Hour(empty=4, full=0, truck_in=0, truck_out=0)
    hours[A, utc(12, 2, 11)] = Hour(empty=5, full=0, truck_in=0, truck_out=0)
    hours[B, utc(12, 2, 10)] = Hour(empty=5, full=0, truck_in=0, truck_out=0)
    hours[B, utc(12, 2, 11)] = Hour(empty=6, full=0, truck_in=0, truck_out=0)
    hours[B, utc(12, 2, 9)] = Hour(empty=5, full=0, truck_in=0, truck_out=0)
    hours[B, utc(12, 2, 8)] = Hour(empty=5, full=0, truck_in=0, truck_out=0)
    hours[B, utc(12, 2, 7)] = Hour(empty=5, full=0, truck_in=0, truck_out=0)
    assert observed.troubles(hours, [A, B], CLOCKS) == [Trouble(A, "add_bikes", utc(12, 2, 10))]


def test_a_trouble_needs_each_of_its_2_clocks_before_in_the_run() -> None:
    hours, _ = _world()
    gap = [clock for clock in CLOCKS if clock != utc(12, 2, 9)]  # no run at 09:00
    assert observed.troubles(hours, [A, B], gap) == []


def test_caught_ahead_goes_by_the_earliest_flag() -> None:
    hours, found = _world()
    flagged = {
        utc(12, 2, 8): [Listed(A, "add_bikes", 2)],
        utc(12, 2, 10): [Listed(A, "add_bikes", 2)],
    }
    day = observed.count(flagged, hours, [A, B], CLOCKS, found)[DAY]
    assert (day.leads, day.caught_ahead) == ([2], 1)


def test_a_van_moving_bikes_the_other_way_leaves_the_flag_false() -> None:
    hours = _quiet(A, B)
    hours[A, utc(12, 2, 8)] = Hour(empty=0, full=0, truck_in=0, truck_out=6)
    flagged = {CLOCKS[0]: [Listed(A, "add_bikes", 3)]}
    day = observed.count(flagged, hours, [A, B], CLOCKS, [])[DAY]
    assert (day.flags_false, day.flags_van) == (1, 0)


def test_day_resampling_draws_2000_full_resamples_from_a_fixed_seed() -> None:
    values = [0.31, 1.72, 2.25, 3.94, 4.13, 5.68, 6.07, 7.5]
    mean = lambda picked: sum(picked) / len(picked)
    assert stats.resampled_range(values, mean) == pytest.approx((2.42375, 5.5375))


def test_a_trouble_at_the_third_clock_of_a_run_counts() -> None:
    hours, _ = _world()  # the trouble starts at 10:00
    run = [utc(12, 2, hour) for hour in range(8, 13)]  # the run starts at 08:00
    assert observed.troubles(hours, [A, B], run) == [Trouble(A, "add_bikes", utc(12, 2, 10))]
