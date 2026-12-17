"""The settings file reads, and holds what was chosen."""

import decimal

import pytest

from velib.agent.job.setup import settings


def test_the_settings_file_holds_the_chosen_values() -> None:
    chosen = settings.job_settings()
    assert chosen.need_list.min_turned_away == 1.0
    assert (chosen.web_search.results, chosen.web_search.chars_per_result) == (5, 1500)
    assert chosen.anomaly.low_level == decimal.Decimal("0.05")


@pytest.mark.parametrize("wrong", [{"min_turned_away": 0}, {"length": 5}])
def test_a_list_of_every_station_or_with_a_length_is_refused(wrong: dict[str, float]) -> None:
    good = {"min_turned_away": 1.0, "chosen_on": "x"}
    settings.NeedListSettings.model_validate(good)
    with pytest.raises(ValueError, match=r"greater than 0|Extra inputs are not permitted"):
        settings.NeedListSettings.model_validate(good | wrong)


def test_the_development_ten() -> None:
    ten = settings.development_stations()
    assert len(ten) == 10
    assert ten[0] == 1056715831
