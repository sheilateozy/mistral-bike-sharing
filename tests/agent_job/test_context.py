"""Paris times, deadlines and the proposal, as the run's context states them."""

import datetime

from velib.agent.job import context, needs

CLOCK = datetime.datetime(2026, 12, 1, 13, tzinfo=datetime.UTC)  # 14:00 in Paris


def test_paris_times_name_the_start_of_an_hour() -> None:
    assert context.paris_start(CLOCK + context.HOUR) == "14:00"
    assert context.paris_moment(CLOCK) == "Tue 1 Dec 14:00"


def test_by_when_choices_are_the_clock_hours_t_to_t_plus_2() -> None:
    assert context.by_when_choices(CLOCK) == ["14:00", "15:00", "16:00"]
    assert context.by_when_label(CLOCK, 0) == "now"
    assert context.by_when_label(CLOCK, 1) == "14:00"
    assert context.by_when_label(CLOCK, 3) == "16:00"
    assert context.by_when_label(CLOCK, None) is None


def test_proposal_is_the_need_or_no_move() -> None:
    need = needs.Need(
        station_id=1, direction="add_bikes", bikes_needed=4, by_when_step=2, could_empty=True
    )
    assert context.proposal(CLOCK, need).model_dump() == {
        "direction": "add_bikes",
        "bikes_needed": 4,
        "by_when": "15:00",
    }
    zero = need.model_copy(update={"bikes_needed": 0})
    assert context.proposal(CLOCK, zero).by_when is None
    assert context.proposal(CLOCK, zero).direction == "add_bikes"
    assert context.proposal(CLOCK, None).model_dump() == {
        "direction": None,
        "bikes_needed": 0,
        "by_when": None,
    }
