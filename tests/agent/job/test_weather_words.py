"""Weather codes become words before the model sees them."""

import pytest

from velib.agent.job.gather_facts.weather_words import weather_words

# Open-Meteo's own table of WMO weather codes, copied from its forecast API docs.
OPEN_METEO_TABLE = {
    0: "Clear sky",
    1: "Mainly clear",
    2: "Partly cloudy",
    3: "Overcast",
    45: "Fog",
    48: "Depositing rime fog",
    51: "Light drizzle",
    53: "Moderate drizzle",
    55: "Dense drizzle",
    56: "Light freezing drizzle",
    57: "Dense freezing drizzle",
    61: "Slight rain",
    63: "Moderate rain",
    65: "Heavy rain",
    66: "Light freezing rain",
    67: "Heavy freezing rain",
    71: "Slight snowfall",
    73: "Moderate snowfall",
    75: "Heavy snowfall",
    77: "Snow grains",
    80: "Slight rain showers",
    81: "Moderate rain showers",
    82: "Violent rain showers",
    85: "Slight snow showers",
    86: "Heavy snow showers",
    95: "Thunderstorm",
    96: "Thunderstorm with slight hail",
    97: "Heavy thunderstorm",
    99: "Thunderstorm with heavy hail",
}


@pytest.mark.parametrize(("code", "words"), OPEN_METEO_TABLE.items())
def test_every_code_open_meteo_lists_has_its_words(code: int, words: str) -> None:
    """Each code in Open-Meteo's table reads as Open-Meteo words it, in lower case."""
    assert weather_words(code) == words.lower()


def test_a_code_open_meteo_does_not_list_says_so_and_keeps_the_number() -> None:
    """An unlisted code doesn't fail the brief, and isn't given a made-up meaning."""
    assert weather_words(4) == "weather code 4 (not in Open-Meteo's list)"


def test_a_missing_code_says_not_reported() -> None:
    """An hour with no weather code reads as not reported, not as clear sky."""
    assert weather_words(None) == "not reported"
