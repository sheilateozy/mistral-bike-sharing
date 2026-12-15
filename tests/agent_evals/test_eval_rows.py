"""The scorer's results as `agent.evals` rows: field names, which runs get a row, and the averages."""

import datetime
import json
import uuid

import pytest

from velib.agent import tables
from velib.agent.evals import eval_rows, forecast_scores
from velib.agent.evals.eval_rows import Card, Saved
from velib.agent.job.run import RunSet

REPLAY = RunSet(tables.RunKind.REPLAY, "night-a")
T = datetime.datetime(2026, 12, 4, 8, tzinfo=datetime.UTC)
HOUR = datetime.timedelta(hours=1)


def _card(**changes: object) -> Card:
    """A scored card on the need list that the agent kept, both saving 2 riders, with no trouble."""
    base = {
        "agent_run_id": uuid.uuid4(),
        "clock": T,
        "station_id": 7,
        "on_need_list": True,
        "changed": False,
        "score": Saved(agent=2.0, code=2.0),
        "outcome": None,
        "outcome_at": None,
    }
    return Card(**(base | changes))  # ty: ignore[invalid-argument-type] # fields as given


def test_move_saves_gives_outcome_at_in_utc_whatever_zone_the_database_used() -> None:
    paris = datetime.timezone(datetime.timedelta(hours=1))
    card = _card(outcome="full", outcome_at=(T + HOUR).astimezone(paris))
    (row,) = eval_rows.move_saves([card], REPLAY)
    assert row.details is not None
    assert row.details["outcome_at"] == (T + HOUR).isoformat()


def test_move_saves_writes_one_row_per_saved_run_with_its_trouble_and_reason() -> None:
    # Unrounded: a fraction of a rider, from the hidden riders' estimate, stays as it is.
    kept = _card(outcome="empty", outcome_at=T + 2 * HOUR, score=Saved(agent=1.25, code=2.0))
    no_move = _card(on_need_list=False, score=Saved(agent=0.0, code=0.0), station_id=8)
    left_out = _card(score="out_of_service", station_id=9)
    rows = eval_rows.move_saves([kept, no_move, left_out], REPLAY)
    assert [(row.agent_run_id, row.value) for row in rows] == [
        (kept.agent_run_id, 1.25),
        (no_move.agent_run_id, 0.0),
        (left_out.agent_run_id, None),
    ]
    assert rows[0].details == {
        "outcome": "empty",
        "outcome_at": (T + 2 * HOUR).isoformat(),
        "unscored": None,
    }
    assert rows[2].details == {"outcome": None, "outcome_at": None, "unscored": "out_of_service"}
    first = rows[0]
    assert (first.metric, first.run_kind, first.label) == ("move_saves", "replay", "night-a")
    assert (first.paris_day, first.clock) == (None, None)
    json.dumps(first.details)  # stored as JSON


def test_code_saves_writes_only_the_runs_on_the_need_list() -> None:
    listed = _card(score=Saved(agent=3.0, code=1.5), changed=True)
    anomaly_only = _card(on_need_list=False, score=Saved(agent=0.0, code=0.0), station_id=8)
    rows = eval_rows.code_saves([listed, anomaly_only], REPLAY)
    assert [(row.metric, row.agent_run_id, row.value, row.details) for row in rows] == [
        ("code_saves", listed.agent_run_id, 1.5, None)
    ]


def test_per_decision_averages_the_scored_cards_and_counts_the_changed_ones() -> None:
    cards = [
        _card(score=Saved(agent=4.0, code=1.0), changed=True),  # better by 3
        _card(score=Saved(agent=-1.0, code=2.0), changed=True),  # worse by 3
        _card(score=Saved(agent=2.0, code=2.0), changed=True),  # same
        _card(score=Saved(agent=3.0, code=3.0)),  # kept
        _card(score=Saved(agent=0.0, code=0.0), on_need_list=False),  # no move, off the list
        _card(score="few_flow_marks", changed=True),
    ]
    row = eval_rows.per_decision(cards, REPLAY)
    assert row.metric == "per_decision"
    assert row.value == pytest.approx(8.0 / 5)
    assert row.details == {
        "code": pytest.approx(8.0 / 5),
        "decisions": 5,
        "changed": 3,
        "better": 1,
        "worse": 1,
        "same": 1,
    }
    assert (row.agent_run_id, row.paris_day, row.clock) == (None, None, None)


def test_per_decision_with_no_scored_card_has_no_average() -> None:
    row = eval_rows.per_decision([_card(score="few_flow_marks")], REPLAY)
    assert row.value is None
    assert row.details == {
        "code": None,
        "decisions": 0,
        "changed": 0,
        "better": 0,
        "worse": 0,
        "same": 0,
    }


@pytest.mark.parametrize(
    ("why", "reason"),
    [
        ("out_of_service", "out_of_service"),
        ("missing_flows", "few_flow_marks"),
        ("missing_status", "few_flow_marks"),
        ("missing_hour", "few_flow_marks"),
        ("no_reading", "few_flow_marks"),
        ("missing_calendar", "few_flow_marks"),
    ],
)
def test_every_reason_a_window_is_left_out_maps_to_the_specs_two(why: str, reason: str) -> None:
    assert eval_rows.unscored_reason(why) == reason


def test_an_unknown_reason_is_refused() -> None:
    with pytest.raises(ValueError, match="dead_station"):
        eval_rows.unscored_reason("dead_station")


def _misses() -> list[forecast_scores.Miss]:
    """Two days of misses: every series and step, Timestral 1 off and averages 3 off on day 1."""
    found = []
    for day, (timestral, averages) in (
        (datetime.date(2026, 12, 1), (1.0, 3.0)),
        (datetime.date(2026, 12, 2), (2.0, 1.0)),
    ):
        for series in forecast_scores.SERIES:
            for step in (1, 2, 3):
                found.append(
                    forecast_scores.Miss(
                        day, 9, step, series, stuck=False, timestral=timestral, averages=averages
                    )
                )
    return found


def test_forecast_accuracy_holds_each_series_and_step_and_the_days() -> None:
    accuracy = json.loads(json.dumps(forecast_scores.accuracy(_misses())))
    row = eval_rows.forecast_accuracy(accuracy, REPLAY)
    assert (row.metric, row.value) == ("forecast_accuracy", None)
    details = row.details
    assert details is not None
    assert set(details) == {"bikes", "pickups", "returns", "days"}
    assert details["days"] == 2
    assert set(details["bikes"]) == {"1", "2", "3"}
    # Day 1: averages 2 worse; day 2: 1 better. Pooled lead (2 - 1) / 2 = 0.5.
    assert details["pickups"]["2"] == {
        "timestral": 1.5,
        "averages": 2.0,
        "lead": 0.5,
        "low": None,  # under 5 days: no range
        "high": None,
    }
    json.dumps(details)


def test_forecast_chances_lists_each_band_with_its_middle_and_what_happened() -> None:
    day = datetime.date(2026, 12, 1)
    chances = [
        forecast_scores.Chance(day, 1, "full", 0.22, happened=True),
        forecast_scores.Chance(day, 2, "full", 0.28, happened=False),
        forecast_scores.Chance(day, 3, "full", 0.24, happened=False),
        forecast_scores.Chance(day, 1, "full", 0.91, happened=True),
        forecast_scores.Chance(day, 1, "empty", 0.05, happened=False),
        forecast_scores.Chance(day, None, "full", 0.55, happened=True),  # the need list's own
    ]
    honesty = json.loads(json.dumps(forecast_scores.honesty(chances)))
    row = eval_rows.forecast_chances(honesty, REPLAY)
    assert (row.metric, row.value) == ("forecast_chances", None)
    assert row.details == {
        "full": [
            {"stated": 25, "happened": pytest.approx(100 / 3), "forecasts": 3},
            {"stated": 95, "happened": 100.0, "forecasts": 1},
        ],
        "empty": [{"stated": 5, "happened": 0.0, "forecasts": 1}],
    }


DAY = datetime.date(2026, 12, 2)


def _hour(
    station_id: int, clock: datetime.datetime, day: datetime.date = DAY, **rungs: float
) -> dict[str, object]:
    """A `day_hours.csv` row as the scorer builds it: riders each rung turned away in the hour."""
    base = {"paris_date": day.isoformat(), "clock": clock.isoformat(), "station_id": station_id}
    if not rungs:
        return base | {"scored": False, "why_not_scored": "missing_flows"}
    return base | {"scored": True, "why_not_scored": "", "code": 0.0, "averages": 0.0} | rungs


def test_day_saves_so_far_runs_the_total_up_hour_by_hour_across_stations() -> None:
    first, second, third = T, T + HOUR, T + 2 * HOUR
    hours = [
        _hour(1, first, no_move=1.0, agent=0.0),
        _hour(1, second),  # left out: adds nothing
        _hour(1, third, no_move=2.0, agent=0.0),
        _hour(2, first, no_move=0.0, agent=0.0),
        _hour(2, second, no_move=0.0, agent=1.0),  # the agent's move cost a rider here
        _hour(2, third, no_move=0.0, agent=0.0),
        # The next day's first hour starts its own total.
        _hour(1, first + 24 * HOUR, DAY + datetime.timedelta(days=1), no_move=1.0, agent=0.0),
    ]
    rows = eval_rows.day_saves_so_far(hours, REPLAY)
    assert [(row.metric, row.paris_day, row.clock, row.value) for row in rows] == [
        ("day_saves_so_far", DAY, first, 1.0),
        ("day_saves_so_far", DAY, second, 0.0),
        ("day_saves_so_far", DAY, third, 2.0),
        ("day_saves_so_far", DAY + datetime.timedelta(days=1), first + 24 * HOUR, 1.0),
    ]
    assert {(row.agent_run_id, row.details) for row in rows} == {(None, None)}


def _day(station_id: int, day: datetime.date, fill: str = "served_rate", **found: object) -> dict:
    """A `whole_day.csv` row: riders each rung turned away over the day, and hours left out."""
    base = {"paris_date": day.isoformat(), "station_id": station_id, "fill": fill}
    return base | {"scored": True, "unscored_hours": 0, "averages": 0.0} | found


def test_day_saves_sums_the_stations_and_counts_the_hours_left_out() -> None:
    days = [
        _day(1, DAY, no_move=3.0, code=1.0, agent=1.0, unscored_hours=2),
        _day(2, DAY, no_move=0.0, code=0.5, agent=0.0),
        _day(3, DAY, scored=False, unscored_hours=24),
        # Another estimate: read for neither the riders nor the hours left out.
        _day(1, DAY, "served_rate_x0.5", no_move=9.0, code=0.0, agent=0.0, unscored_hours=5),
    ]
    rows = eval_rows.day_saves(days, {DAY: 5.0}, REPLAY)
    assert [(row.metric, row.paris_day, row.clock, row.value, row.details) for row in rows] == [
        ("day_saves", DAY, None, 2.0, {"code": 1.5, "hindsight": 5.0, "unscored_hours": 26})
    ]
    unbuilt = eval_rows.day_saves(days, {}, REPLAY)
    assert unbuilt[0].details is not None
    assert unbuilt[0].details["hindsight"] is None


def _period_days(count: int) -> list[dict]:
    """`count` days at one station: the agent saves 4, 2, 3, 5, 6; code saves 3, 3, 3, 3, 5."""
    agent, code = [4.0, 2.0, 3.0, 5.0, 6.0], [3.0, 3.0, 3.0, 3.0, 5.0]
    rows = []
    for n in range(count):
        day = DAY + datetime.timedelta(days=n)
        rows.append(_day(1, day, no_move=10.0, agent=10.0 - agent[n], code=10.0 - code[n]))
        rows.append(_day(1, day, "served_rate_x0.5", no_move=5.0, agent=4.0, code=4.0))
        rows.append(_day(1, day, "served_rate_x1.5", no_move=20.0, agent=17.0, code=17.0))
    return rows


def test_period_saves_totals_the_days_and_counts_the_days_won_against_code() -> None:
    days = _period_days(5)
    hindsight = {DAY + datetime.timedelta(days=n): 8.0 for n in range(5)}
    row = eval_rows.period_saves(days, hindsight, REPLAY)
    assert (row.metric, row.value) == ("period_saves", 20.0)
    details = row.details
    assert details is not None
    assert {key: details[key] for key in details if key not in ("low", "high")} == {
        "code": 17.0,
        "hindsight": 40.0,
        "at_half": 5.0,
        "at_one_and_half": 15.0,
        "days": 5,
        "days_won": 3,
        "days_lost": 1,
        "days_tied": 1,
    }
    # The range of the agent's total, resampling whole days: around 20, not a point.
    assert details["low"] < 20.0 < details["high"]


def test_period_saves_under_5_days_has_no_range_and_a_missing_hindsight_has_none() -> None:
    days = _period_days(4)
    row = eval_rows.period_saves(days, {DAY: 8.0}, REPLAY)
    assert row.value == 14.0
    assert row.details is not None
    assert (row.details["low"], row.details["high"], row.details["hindsight"]) == (None, None, None)


def test_flags_in_time_holds_the_agents_deadline_figures() -> None:
    deadline = {
        "troubles": 7,
        "flagged_before": 3,
        "median_warning_hours": 2.0,
        "flags": 9,
        "flags_saw_trouble": 5,
        "flags_truck": 1,
        "flags_without_trouble": 3,
    }
    row = eval_rows.flags_in_time(deadline, REPLAY)
    assert (row.metric, row.value) == ("flags_in_time", None)
    assert row.details == {
        "troubles": 7,
        "flagged_before": 3,
        "median_warning_hours": 2.0,
        "flags": 9,
        "flags_without_trouble": 3,
    }
