"""Paris times and deadlines, as the run's context states them."""

import datetime

import pytest

from velib.agent.job.gathering import context

CLOCK = datetime.datetime(2026, 12, 1, 13, tzinfo=datetime.UTC)  # 14:00 in Paris


@pytest.mark.parametrize(
    ("code", "district"),
    [
        ("6022", 6),
        ("3010", 3),
        ("1001", 1),
        ("18020", 18),
        ("20116", 20),
        ("15112", 15),
        ("21010", None),  # a suburb: Boulogne-Billancourt's codes start 21
        ("92001", None),
        ("0123", None),  # no arrondissement 0
        ("123", None),  # too short to hold a district
        ("123456", None),
        ("6O22", None),  # not all digits
        ("", None),
    ],
)
def test_the_arrondissement_is_read_from_the_start_of_the_station_code(
    code: str, district: int | None
) -> None:
    assert context.arrondissement(code) == district


def test_paris_times_name_the_start_of_an_hour() -> None:
    assert context.paris_start(CLOCK + context.HOUR) == "14:00"
    assert context.paris_moment(CLOCK) == "Tue 1 Dec 14:00"


def test_by_when_choices_are_the_two_hours_after_now() -> None:
    # The clock hour t itself is left out: it would only be another name for "now".
    assert context.by_when_choices(CLOCK) == ["15:00", "16:00"]
