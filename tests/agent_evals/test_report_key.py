"""The comparison of the agent's reports with the answer key: plain code, no model."""

import datetime

import pytest

from velib.agent.evals import report_key
from velib.agent.evals.answer_key import AnswerKey, Problem

DAY = datetime.date(2026, 12, 10)


def _clock(hour: int) -> datetime.datetime:
    """A run's clock at `hour` Paris on the day (Paris is UTC+1 in December)."""
    return (
        datetime.datetime(2026, 12, 10, hour - 1, tzinfo=datetime.UTC)
        if hour
        else (datetime.datetime(2026, 12, 9, 23, tzinfo=datetime.UTC))
    )


def _run(hour: int, *kinds: str, anomaly: bool = False) -> report_key.StationRun:
    """A run at `hour` Paris that reported `kinds`."""
    return report_key.StationRun(clock=_clock(hour), anomaly_fired=anomaly, reports=kinds)


def _problem(kind: str, first: str, last: str, **changed: object) -> Problem:
    """A sure problem of `kind`, seen from its first hour, with `changed`."""
    fields: dict[str, object] = {
        "kind": kind,
        "from_hour": first,
        "until_hour": last,
        "visible_from": first,
        "evidence": "It shows [q1].",
        "certainty": "sure",
    }
    return Problem.model_validate(fields | changed)


def _key(*problems: Problem) -> AnswerKey:
    """A key of `problems`."""
    return AnswerKey(problems=list(problems))


def _verdicts(scored: report_key.Scored) -> list[tuple[str, str, str, str]]:
    """Each report's kind, hours and verdict."""
    return [(one.kind, one.from_hour, one.until_hour, one.verdict) for one in scored.reports]


def test_the_same_report_in_hours_that_follow_each_other_counts_once_and_is_right() -> None:
    key = _key(_problem("station_fault", "09:00", "11:00"))
    runs = [_run(10, "station_fault"), _run(11, "station_fault"), _run(12, "station_fault")]

    scored = report_key.compare(key, runs, DAY)

    # Each run's report covers the hour before its clock and the clock's own hour.
    assert _verdicts(scored) == [("station_fault", "09:00", "12:00", "right")]
    assert (scored.right, scored.wrong, scored.unsure, scored.missed) == (1, 0, 0, 0)
    assert scored.value == 1.0


def test_a_kind_the_key_lacks_there_is_wrong_and_a_gap_makes_two_reports() -> None:
    key = _key(_problem("access_blocked", "09:00", "10:00"))
    runs = [_run(10, "station_fault"), _run(14, "station_fault")]

    scored = report_key.compare(key, runs, DAY)

    assert _verdicts(scored) == [
        ("station_fault", "09:00", "10:00", "wrong"),
        ("station_fault", "13:00", "14:00", "wrong"),
    ]
    assert scored.value == 0.0


def test_an_anomaly_report_covers_the_3_hours_before_the_clock_and_its_own_hour() -> None:
    key = _key(_problem("unusual_demand", "07:00", "07:00"))

    scored = report_key.compare(key, [_run(10, "unusual_demand", anomaly=True)], DAY)

    assert _verdicts(scored) == [("unusual_demand", "07:00", "10:00", "right")]


@pytest.mark.parametrize(
    ("problems", "verdict"),
    [
        ((), "right"),
        ((_problem("other", "20:00", "21:00"),), "right"),
        ((_problem("unusual_demand", "08:00", "08:00"),), "wrong"),
        ((_problem("unusual_demand", "08:00", "08:00", certainty="unsure"),), "unsure"),
    ],
    ids=["no-problem", "problem-elsewhere", "problem-there", "unsure-problem-there"],
)
def test_ordinary_or_unexplained_is_right_when_the_key_has_no_problem_there(
    problems: tuple[Problem, ...], verdict: str
) -> None:
    for kind in ("ordinary", "unexplained"):
        scored = report_key.compare(_key(*problems), [_run(10, kind, anomaly=True)], DAY)

        assert _verdicts(scored) == [(kind, "07:00", "10:00", verdict)]


def test_a_report_matching_an_unsure_problem_is_unsure_and_counted_apart() -> None:
    key = _key(_problem("station_fault", "08:00", "12:00", certainty="unsure"))

    scored = report_key.compare(key, [_run(11, "station_fault")], DAY)

    assert _verdicts(scored) == [("station_fault", "10:00", "11:00", "unsure")]
    assert (scored.right, scored.wrong, scored.unsure) == (0, 0, 1)
    assert scored.value is None


def test_a_problem_is_missed_only_when_the_agent_ran_during_it_once_it_could_be_seen() -> None:
    fault = _problem("station_fault", "09:00", "14:00", visible_from="12:00")
    # Runs before 12:00 couldn't know yet; the run at 13:00 could, and reported nothing.
    scored = report_key.compare(_key(fault), [_run(10), _run(11), _run(13)], DAY)
    assert (scored.missed, [one.kind for one in scored.missed_problems]) == (1, ["station_fault"])

    # It reported it at 13:00: not missed.
    scored = report_key.compare(_key(fault), [_run(10), _run(13, "station_fault")], DAY)
    assert scored.missed == 0

    # The agent never ran there once it could be seen: not missed.
    scored = report_key.compare(_key(fault), [_run(10), _run(11), _run(16)], DAY)
    assert scored.missed == 0


def test_unusual_demand_is_missed_only_in_a_run_where_an_anomaly_fired() -> None:
    demand = _problem("unusual_demand", "08:00", "09:00", visible_from="09:00")

    quiet = report_key.compare(_key(demand), [_run(10), _run(11)], DAY)
    fired = report_key.compare(_key(demand), [_run(10, "ordinary", anomaly=True)], DAY)

    assert (quiet.missed, fired.missed) == (0, 1)


def test_a_problem_nobody_could_see_is_listed_not_held_against_the_agent() -> None:
    hidden = _problem("access_blocked", "09:00", "12:00", visible_from=None)
    unsure = _problem("station_fault", "09:00", "12:00", certainty="unsure")

    scored = report_key.compare(_key(hidden, unsure), [_run(10), _run(11)], DAY)

    assert scored.missed == 0
    assert [one.kind for one in scored.not_seeable] == ["access_blocked"]
    assert [one.kind for one in scored.missed_unsure] == ["station_fault"]


def test_runs_of_other_days_are_left_out() -> None:
    other_day = report_key.StationRun(
        clock=datetime.datetime(2026, 12, 10, 23, tzinfo=datetime.UTC),
        anomaly_fired=False,
        reports=("station_fault",),
    )

    assert report_key.compare(_key(), [other_day], DAY).reports == []


def test_an_old_faulty_bikes_report_is_left_out_of_the_comparison() -> None:
    """faulty_bikes was dropped; old saved answers may still have it."""
    scored = report_key.compare(_key(), [_run(10, "faulty_bikes", "station_fault")], DAY)

    assert _verdicts(scored) == [("station_fault", "09:00", "10:00", "wrong")]
