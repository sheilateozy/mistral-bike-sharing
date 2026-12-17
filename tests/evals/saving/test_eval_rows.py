"""The scorer's results as `agent.evals` rows: field names, which days and hours get a row, and the totals."""

import datetime
import json

from velib.agent import tables
from velib.agent.job.run import RunSet
from velib.evals.forecast import accuracy as forecast_scores
from velib.evals.saving import eval_rows

REPLAY = RunSet(tables.RunKind.REPLAY, "night-a")
T = datetime.datetime(2026, 12, 4, 8, tzinfo=datetime.UTC)
HOUR = datetime.timedelta(hours=1)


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
                        day,
                        9,
                        step,
                        series,
                        stuck=False,
                        timestral=timestral,
                        averages=averages,
                        station_id=1,
                        clock=T,
                        real=3,
                        levels={},
                    )
                )
    return found


def test_forecast_accuracy_holds_each_series_and_step_and_the_days() -> None:
    ranges = {"bikes": [[1, T.isoformat(), 3, 0, 1, 2, 3, 4, 5]], "pickups": [], "returns": []}
    accuracy = json.loads(json.dumps(forecast_scores.accuracy(_misses()))) | {"ranges": ranges}
    row = eval_rows.forecast_accuracy(
        accuracy, REPLAY, datetime.date(2026, 12, 1), datetime.date(2026, 12, 2)
    )
    assert (row.metric, row.value) == ("forecast_accuracy", None)
    details = row.details
    assert details is not None
    assert set(details) == {
        "bikes", "pickups", "returns", "days", "first_day", "last_day", "ranges",
    }  # fmt: skip
    assert details["ranges"] == ranges
    assert (details["days"], details["first_day"], details["last_day"]) == (
        2,
        "2026-12-01",
        "2026-12-02",
    )
    assert set(details["bikes"]) == {"1", "2", "3"}
    # Averages miss by 2.0 on average, Timestral by 1.5: a miss 25% smaller. No range.
    assert details["pickups"]["2"] == {"timestral": 1.5, "averages": 2.0, "more_accurate": 25.0}
    json.dumps(details)


def test_forecast_accuracy_with_no_case_has_no_percentage() -> None:
    accuracy = json.loads(json.dumps(forecast_scores.accuracy([]))) | {
        "ranges": forecast_scores.ranges([])
    }
    details = eval_rows.forecast_accuracy(accuracy, REPLAY, DAY, DAY).details
    assert details is not None
    assert details["bikes"]["1"] == {"timestral": None, "averages": None, "more_accurate": None}
    assert details["days"] == 0


DAY = datetime.date(2026, 12, 2)


def _hour(
    station_id: int, clock: datetime.datetime, day: datetime.date = DAY, **rungs: float
) -> dict[str, object]:
    """A `day_hours.csv` row as the scorer builds it: riders each rung turned away in the hour."""
    base = {"paris_date": day.isoformat(), "clock": clock.isoformat(), "station_id": station_id}
    if not rungs:
        return base | {"scored": False, "why_not_scored": "missing_flows"}
    return base | {"scored": True, "why_not_scored": "", "code": 0.0} | rungs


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
    return base | {"scored": True, "unscored_hours": 0} | found


def test_day_saves_sums_the_stations_and_counts_the_hours_left_out() -> None:
    days = [
        _day(1, DAY, no_move=3.0, code=1.0, agent=1.0, unscored_hours=2),
        _day(2, DAY, no_move=0.0, code=0.5, agent=0.0),
        _day(3, DAY, scored=False, unscored_hours=24),
        # Another estimate: read for neither the riders nor the hours left out.
        _day(1, DAY, "served_rate_x0.5", no_move=9.0, code=0.0, agent=0.0, unscored_hours=5),
    ]
    rows = eval_rows.day_saves(days, REPLAY, {DAY.isoformat(): 2})
    # `hours`: the hours the job ran that day, on which both code and the agent are scored.
    # No list of stations: the page no longer shows them.
    assert [(row.metric, row.paris_day, row.clock, row.value, row.details) for row in rows] == [
        (
            "day_saves",
            DAY,
            None,
            2.0,
            {
                "code": 1.5,
                "no_move": 3.0,
                "unscored_hours": 26,
                "hours": 2,
            },
        )
    ]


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
    row = eval_rows.period_saves(_period_days(5), REPLAY, hours=40)
    assert (row.metric, row.value) == ("period_saves", 20.0)
    details = row.details
    assert details is not None
    assert {key: details[key] for key in details if key not in ("low", "high")} == {
        "code": 17.0,
        "at_half": 5.0,
        "at_one_and_half": 15.0,
        "days": 5,
        "days_won": 3,
        "days_lost": 1,
        "days_tied": 1,
        "hours": 40,
    }
    # The range of the agent's total, resampling whole days: around 20, not a point.
    assert details["low"] < 20.0 < details["high"]


def test_period_saves_under_5_days_has_no_range() -> None:
    row = eval_rows.period_saves(_period_days(4), REPLAY, hours=30)
    assert row.value == 14.0
    assert row.details is not None
    assert (row.details["low"], row.details["high"]) == (None, None)
