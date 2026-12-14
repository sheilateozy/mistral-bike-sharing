"""What the command line asks for: which hour, which run set, and the web search's cutoff."""

import datetime

import pytest

from velib.agent import tables
from velib.agent.job.__main__ import NotThisHour, plan
from velib.agent.job.run import RunSet

NOW = datetime.datetime(2026, 12, 15, 9, 8, 30, tzinfo=datetime.UTC)
CURRENT = datetime.datetime(2026, 12, 15, 9, tzinfo=datetime.UTC)
PAST = datetime.datetime(2026, 12, 4, 8, tzinfo=datetime.UTC)


def test_with_no_arguments_it_is_the_live_job_for_the_current_hour_with_no_search_cutoff() -> None:
    asked = plan(None, None, NOW)

    assert (asked.clock, asked.live, asked.run_set.label) == (CURRENT, True, None)
    assert asked.published_before is None


def test_a_live_run_of_a_past_hour_is_refused_so_a_missed_hour_is_never_filled_in() -> None:
    with pytest.raises(NotThisHour):
        plan(PAST, None, NOW)
    assert plan(CURRENT, None, NOW).live


def test_a_replay_is_its_labelled_set_and_sees_no_page_published_after_its_clock() -> None:
    asked = plan(PAST, "dev", NOW)

    assert asked.run_set == RunSet(tables.RunKind.REPLAY, "dev")
    assert (asked.clock, asked.live, asked.published_before) == (PAST, False, PAST)


def test_a_replay_needs_its_clock() -> None:
    with pytest.raises(NotThisHour):
        plan(None, "dev", NOW)
