"""Weather codes in words, so the model never has to guess what a bare number means."""

import types
from typing import Final

# Open-Meteo's table "WMO Weather interpretation codes (WW)", from its forecast API
# docs (read 14 Dec 2026), in lower case. The weather tables store these codes.
WMO_WORDS: Final = types.MappingProxyType(
    {
        0: "clear sky",
        1: "mainly clear",
        2: "partly cloudy",
        3: "overcast",
        45: "fog",
        48: "depositing rime fog",
        51: "light drizzle",
        53: "moderate drizzle",
        55: "dense drizzle",
        56: "light freezing drizzle",
        57: "dense freezing drizzle",
        61: "slight rain",
        63: "moderate rain",
        65: "heavy rain",
        66: "light freezing rain",
        67: "heavy freezing rain",
        71: "slight snowfall",
        73: "moderate snowfall",
        75: "heavy snowfall",
        77: "snow grains",
        80: "slight rain showers",
        81: "moderate rain showers",
        82: "violent rain showers",
        85: "slight snow showers",
        86: "heavy snow showers",
        95: "thunderstorm",
        96: "thunderstorm with slight hail",
        97: "heavy thunderstorm",
        99: "thunderstorm with heavy hail",
    }
)


def weather_words(code: int | None) -> str:
    """The plain words for one WMO weather code, as Open-Meteo lists them.

    A code the list doesn't have keeps its number and says so; it never gets a
    guessed meaning. No code at all reads as "not reported".
    """
    if code is None:
        return "not reported"
    return WMO_WORDS.get(code, f"weather code {code} (not in Open-Meteo's list)")
