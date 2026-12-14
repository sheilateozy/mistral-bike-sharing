"""The settings file reads, and holds what was chosen."""

import decimal

import pytest

from velib.agent.job import settings


def test_the_settings_file_holds_the_chosen_values() -> None:
    chosen = settings.job_settings()
    assert chosen.need_list.threshold == decimal.Decimal("0.01")
    assert chosen.need_list.length == 5
    assert chosen.need_list.order == "chance_times_riders"
    assert (chosen.web_search.results, chosen.web_search.chars_per_result) == (5, 1500)
    assert chosen.anomaly.low_level == decimal.Decimal("0.05")


def test_a_threshold_the_spec_does_not_allow_is_refused() -> None:
    with pytest.raises(ValueError, match="not an allowed threshold"):
        settings.NeedListSettings(
            threshold=decimal.Decimal("0.07"),
            threshold_chosen_on="x",
            length=5,
            order="chance",
            sizing_rule="middle_flows",
        )


def test_a_list_longer_than_the_needs_table_takes_is_refused() -> None:
    with pytest.raises(ValueError, match="less than or equal to 5"):
        settings.NeedListSettings(
            threshold=decimal.Decimal("0.01"),
            threshold_chosen_on="x",
            length=6,
            order="chance",
            sizing_rule="middle_flows",
        )


def test_the_development_ten() -> None:
    ten = settings.development_stations()
    assert len(ten) == 10
    assert ten[0] == 1056715831
