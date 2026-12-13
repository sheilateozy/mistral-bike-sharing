"""The stocking plan's arithmetic: playing a day, the turned-away curve, the target and the move."""

import datetime

import pytest

from velib.agent import plan
from velib.agent.plan import Riders, StationFacts, TurnedAway
from velib.agent.tables import DraftRule, StationState

UTC = datetime.UTC


def facts(bikes: int | None = 7, free_docks: int | None = 13, **changed: bool) -> StationFacts:
    """An open, reporting station with 20 docks, 7 of them holding a bike."""
    flags = {"is_installed": True, "is_renting": True, "is_returning": True, "is_dead": False}
    return StationFacts(bikes=bikes, free_docks=free_docks, **(flags | changed))


def day(pickups: list[float], returns: list[float]) -> Riders:
    """A day's riders, hour by hour."""
    return Riders(pickups=tuple(pickups), returns=tuple(returns))


# Nobody rides until a rush that brings 15 more bikes than it takes.
FILLS_UP = day(pickups=[0, 5, 0], returns=[0, 20, 0])
# A morning that takes 6 bikes, then an evening that brings 12 back.
OUT_THEN_BACK = day(pickups=[6, 0], returns=[0, 12])


def test_a_pickup_at_an_empty_station_and_a_return_at_a_full_one_are_each_turned_away() -> None:
    riders = day(pickups=[3, 0], returns=[0, 6])

    played = plan.play_day(2, 5, riders)

    # Hour 1: 2 bikes, 3 riders want one, so 1 finds none. Hour 2: 0 bikes, 6 come back
    # to 5 docks, so 1 finds no dock.
    assert played == TurnedAway(no_bike=1.0, no_dock=1.0)
    assert played.total == 2.0


def test_the_count_carries_from_one_hour_to_the_next() -> None:
    riders = day(pickups=[2, 2, 2], returns=[0, 0, 0])

    assert plan.play_day(5, 10, riders) == TurnedAway(no_bike=1.0, no_dock=0.0)
    assert plan.play_day(6, 10, riders) == TurnedAway(no_bike=0.0, no_dock=0.0)


def test_within_one_hour_returns_and_pickups_cancel_out() -> None:
    # 4 riders bring a bike and 4 take one in the same hour: the simple play lets
    # each bike that comes back serve a rider, even at an empty station.
    assert plan.play_day(0, 10, day(pickups=[4], returns=[4])) == TurnedAway(0.0, 0.0)


def test_a_day_is_not_whole_riders() -> None:
    played = plan.play_day(1, 4, day(pickups=[2.5, 0.0], returns=[0.25, 6.5]))

    # Hour 1: 1 + 0.25 - 2.5 = -1.25. Hour 2: 0 + 6.5 = 6.5, which is 2.5 over 4 docks.
    assert played == TurnedAway(no_bike=1.25, no_dock=2.5)


def test_pickups_and_returns_must_cover_the_same_hours() -> None:
    with pytest.raises(ValueError, match="2 hours of pickups and 3 of returns"):
        day(pickups=[1, 1], returns=[1, 1, 1])


def test_the_curve_has_one_point_for_every_count_from_empty_to_full() -> None:
    curve = plan.turned_away_curve(3, day(pickups=[2], returns=[0]))

    assert curve == [
        TurnedAway(no_bike=2.0, no_dock=0.0),
        TurnedAway(no_bike=1.0, no_dock=0.0),
        TurnedAway(no_bike=0.0, no_dock=0.0),
        TurnedAway(no_bike=0.0, no_dock=0.0),
    ]


def test_a_station_that_fills_up_gets_a_low_target_and_bikes_taken_away() -> None:
    draft = plan.draft_plan(facts(bikes=18, free_docks=2), FILLS_UP)

    # 15 more bikes come than go. From 5 bikes or fewer, all 15 fit in 20 docks.
    assert draft.station_state == StationState.OPEN
    assert draft.docks == 20
    assert draft.count == 18
    assert draft.target == 5
    assert (draft.good_low, draft.good_high) == (0, 6)
    assert draft.turned_away_at_count == 13.0
    assert draft.turned_away_at_target == 0.0
    assert draft.draft_move == -13
    assert draft.draft_rule == DraftRule.MOVE
    assert draft.curve is not None
    assert [point.total for point in draft.curve[4:8]] == [0.0, 0.0, 1.0, 2.0]


def test_a_station_that_drains_gets_bikes_brought_in() -> None:
    draft = plan.draft_plan(facts(bikes=1, free_docks=19), day(pickups=[9, 0], returns=[0, 1]))

    assert draft.target == 9
    assert draft.draft_move == 8
    assert draft.draft_rule == DraftRule.MOVE


def test_when_several_counts_tie_for_the_lowest_the_target_is_the_one_nearest_the_count() -> None:
    # From 6 to 14 bikes nobody is turned away: 6 can go out, and the 12 that come back
    # still fit in 20 docks.
    high = plan.draft_plan(facts(bikes=19, free_docks=1), OUT_THEN_BACK)
    low = plan.draft_plan(facts(bikes=2, free_docks=18), OUT_THEN_BACK)

    assert (high.target, high.draft_move) == (14, -5)
    assert (low.target, low.draft_move) == (6, 4)
    assert (high.good_low, high.good_high) == (low.good_low, low.good_high) == (5, 15)


def test_two_counts_that_tie_only_up_to_float_rounding_still_tie() -> None:
    riders = day(pickups=[4.1, 0], returns=[0, 4.2])
    curve = plan.turned_away_curve(5, riders)

    # In exact arithmetic 4 bikes and 5 bikes both turn away 0.1 riders. In floats the
    # two differ in their last digits, and the nearer one must still win.
    assert curve[4].total != curve[5].total
    assert curve[4].total == pytest.approx(0.1)
    assert curve[5].total == pytest.approx(0.1)
    assert plan.draft_plan(facts(bikes=5, free_docks=0), riders).target == 5
    assert plan.draft_plan(facts(bikes=0, free_docks=5), riders).target == 4


def test_no_truck_is_sent_when_the_count_is_within_one_rider_of_the_lowest() -> None:
    draft = plan.draft_plan(facts(bikes=5, free_docks=15), OUT_THEN_BACK)

    # 5 bikes turn 1 rider away; the nearest count that turns away nobody is 6.
    assert draft.turned_away_at_count == 1.0
    assert draft.target == 6
    assert draft.turned_away_at_target == 0.0
    assert draft.draft_move == 0
    assert draft.draft_rule == DraftRule.IN_GOOD_RANGE


def test_a_truck_is_sent_when_the_count_is_just_outside_the_good_range() -> None:
    draft = plan.draft_plan(facts(bikes=4, free_docks=16), OUT_THEN_BACK)

    assert draft.turned_away_at_count == 2.0
    assert (draft.target, draft.draft_move, draft.draft_rule) == (6, 2, DraftRule.MOVE)


def test_a_count_at_the_target_needs_no_truck() -> None:
    draft = plan.draft_plan(facts(bikes=9, free_docks=11), OUT_THEN_BACK)

    assert (draft.target, draft.draft_move, draft.draft_rule) == (9, 0, DraftRule.IN_GOOD_RANGE)


@pytest.mark.parametrize("flag", ["is_installed", "is_renting", "is_returning"])
def test_a_station_flagged_out_of_service_gets_no_truck_and_no_target(flag: str) -> None:
    draft = plan.draft_plan(facts(bikes=18, free_docks=2, **{flag: False}), FILLS_UP)

    assert draft.station_state == StationState.SHUT
    assert (draft.draft_move, draft.draft_rule) == (0, DraftRule.SHUT)
    assert (draft.docks, draft.count) == (20, 18)
    assert draft.target is None
    assert (draft.good_low, draft.good_high) == (None, None)
    assert (draft.turned_away_at_count, draft.turned_away_at_target) == (None, None)
    assert (draft.anchor_drain_more, draft.anchor_fill_more) == (None, None)
    assert draft.curve is None


@pytest.mark.parametrize(
    "silent",
    [
        None,
        facts(bikes=18, free_docks=2, is_dead=True),
        facts(bikes=None, free_docks=None),
        facts(bikes=7, free_docks=None),
        # Dead and flagged shut: the flags are as stale as the count.
        facts(bikes=18, free_docks=2, is_dead=True, is_renting=False),
    ],
)
def test_a_station_that_stopped_reporting_gets_no_truck_and_no_target(
    silent: StationFacts | None,
) -> None:
    draft = plan.draft_plan(silent, FILLS_UP)

    assert draft.station_state == StationState.SILENT
    assert (draft.draft_move, draft.draft_rule) == (0, DraftRule.SILENT)
    # Its last numbers are stale, so the plan keeps none of them.
    assert (draft.docks, draft.count) == (None, None)
    assert draft.target is None
    assert draft.curve is None


def test_a_station_with_no_fresh_count_has_no_docks_or_count() -> None:
    draft = plan.draft_plan(facts(bikes=None, free_docks=None), FILLS_UP)

    assert (draft.docks, draft.count) == (None, None)


def test_the_two_anchors_are_the_targets_of_a_day_that_drains_more_and_one_that_fills_more() -> (
    None
):
    draft = plan.draft_plan(
        facts(bikes=18, free_docks=2),
        FILLS_UP,
        drain_more=day(pickups=[0, 12, 0], returns=[0, 14, 0]),
        fill_more=day(pickups=[0, 2, 0], returns=[0, 21, 0]),
    )

    # Draining more: only 2 more bikes come than go, so 18 is already the nearest best count.
    # Filling more: 19 more come than go, so only 1 bike or none leaves room for them all.
    assert draft.target == 5
    assert draft.anchor_drain_more == 18
    assert draft.anchor_fill_more == 1


def test_without_the_outer_forecast_levels_there_are_no_anchors() -> None:
    draft = plan.draft_plan(facts(bikes=18, free_docks=2), FILLS_UP)

    assert (draft.anchor_drain_more, draft.anchor_fill_more) == (None, None)


def test_an_open_station_needs_a_forecast() -> None:
    with pytest.raises(ValueError, match="no forecast"):
        plan.draft_plan(facts(), None)


def test_the_planned_hours_are_the_fourteen_that_start_from_six_to_seven_in_the_evening() -> None:
    ends = plan.plan_hour_ends(datetime.date(2026, 12, 12))

    # Paris is UTC+1 in December. `ts` is the END of an hour, so 06:00 to 07:00 in
    # Paris is the row stamped 06:00 UTC.
    first = datetime.datetime(2026, 12, 12, 6, tzinfo=UTC)
    assert ends == [first + datetime.timedelta(hours=hour) for hour in range(14)]
    assert ends[-1] == datetime.datetime(2026, 12, 12, 19, tzinfo=UTC)


def test_the_planned_hours_follow_paris_summer_time() -> None:
    ends = plan.plan_hour_ends(datetime.date(2027, 7, 1))

    # Paris is UTC+2 in July: 06:00 to 07:00 there ends at 05:00 UTC.
    assert ends[0] == datetime.datetime(2027, 7, 1, 5, tzinfo=UTC)
    assert ends[-1] == datetime.datetime(2027, 7, 1, 18, tzinfo=UTC)


@pytest.mark.parametrize(
    ("as_of", "planned"),
    [
        # 01:30 in Paris: the plan is for the day that starts at 06:00 the same morning.
        (datetime.datetime(2026, 12, 12, 0, 30, tzinfo=UTC), datetime.date(2026, 12, 12)),
        # 06:00 in Paris exactly: still that day.
        (datetime.datetime(2026, 12, 12, 5, 0, tzinfo=UTC), datetime.date(2026, 12, 12)),
        # A minute later the day has begun, so the next plan is for tomorrow.
        (datetime.datetime(2026, 12, 12, 5, 1, tzinfo=UTC), datetime.date(2026, 12, 13)),
        # 23:30 in Paris on the 11th.
        (datetime.datetime(2026, 12, 11, 22, 30, tzinfo=UTC), datetime.date(2026, 12, 12)),
    ],
)
def test_the_planned_day_is_the_next_one_to_start(
    as_of: datetime.datetime, planned: datetime.date
) -> None:
    assert plan.plan_date_for(as_of) == planned
