"""Facts for one station's run, as the hourly job would hand them, for the station task's tests.

The clock is Tuesday 1 December 2026, 13:00 UTC: 14:00 in Paris. The station
holds 18 bikes in 20 docks, and code proposes taking 6 away by 15:00.
"""

import datetime
from typing import Any

from velib.agent.review.station.facts import (
    AnomalyFacts,
    AnomalyHour,
    EarlierAnswer,
    EarlierReport,
    Proposal,
    StationFacts,
    StationState,
    StepFacts,
    ThreeLevels,
    WeatherHour,
)

CLOCK = datetime.datetime(2026, 12, 1, 13, 0, tzinfo=datetime.UTC)
STARTS = ("14:00", "15:00", "16:00")


def _step(number: int) -> StepFacts:
    """One of the next three hours, with numbers that differ by step."""
    return StepFacts(
        step=number,
        paris_start=STARTS[number - 1],
        chance_full=[0.10, 0.35, 0.60][number - 1],
        chance_empty=0.01,
        bikes=ThreeLevels(low=15.2 + number, middle=17.4 + number, high=19.6),
        pickups=ThreeLevels(low=1.0, middle=2.5 + number, high=6.25),
        returns=ThreeLevels(low=3.0, middle=7.75, high=12.5 + number),
        pickups_average=3.0 + number,
        returns_average=8.25 + number,
        usual_pickups=[3.1, 2.9, None][number - 1],
        usual_returns=[8.4, 9.2, None][number - 1],
    )


def _anomaly_hour(start: str, pickups: int) -> AnomalyHour:
    """One of the three hours that just ended at a station that went quiet."""
    return AnomalyHour(
        paris_start=start,
        pickups=pickups,
        returns=1,
        forecast_pickups=ThreeLevels(low=2.0, middle=5.5, high=9.0),
        forecast_returns=ThreeLevels(low=1.5, middle=4.5, high=8.0),
        usual_pickups=6.3,
        usual_returns=4.9,
        bikes=18,
        free_docks=2,
        minutes_full=0,
        minutes_empty=0,
    )


QUIET = AnomalyFacts(
    kind="quiet",
    hours=[_anomaly_hour("11:00", 0), _anomaly_hour("12:00", 0), _anomaly_hour("13:00", 1)],
)

EARLIER = EarlierAnswer(
    paris_time="Tue 1 Dec 12:00",
    decision="change",
    direction="remove_bikes",
    bikes_needed=4,
    by_when="13:00",
    reason="A market fills the square on Tuesdays.",
    reports=[EarlierReport(kind="station_fault", reason="Its count has not moved since 09:00.")],
    note_for_next_run="No transport strike today. Market until 13:30.",
)


def station_facts(**changes: Any) -> StationFacts:
    """Facts for a need-list station with no anomaly; `changes` replaces any field."""
    fields: dict[str, Any] = {
        "clock": CLOCK,
        "paris_time": "14:00",
        "paris_date": "Tuesday 1 December 2026",
        "weekday": "Tuesday",
        "day_kind": "working day",
        "on_need_list": True,
        "anomaly_fired": False,
        "station_id": 213688169,
        "name": "Godard - Rivoli",
        "latitude": 48.860112345,
        "longitude": 2.341287654,
        "arrondissement": 1,
        "bikes_now": 18,
        "docks": 20,
        "proposal": Proposal(direction="remove_bikes", bikes_needed=6, by_when="15:00"),
        "steps": [_step(1), _step(2), _step(3)],
        "state": StationState(
            renting=True, returning=True, installed=True, dead=False, hours_since_last_trip=0
        ),
        "weather": [
            WeatherHour(
                paris_start=start,
                words="slight rain",
                rain_mm=0.4,
                temperature_c=7.5,
                wind_kmh=14.0,
            )
            for start in STARTS
        ],
        "earlier": [EARLIER],
        "anomaly": None,
        "by_when_choices": list(STARTS),
    }
    return StationFacts(**(fields | changes))


def anomaly_facts(**changes: Any) -> StationFacts:
    """Facts for a station that is here only because it went quiet: code proposes no move."""
    fields: dict[str, Any] = {
        "on_need_list": False,
        "anomaly_fired": True,
        "anomaly": QUIET,
        "proposal": Proposal(direction=None, bikes_needed=0, by_when=None),
    }
    return station_facts(**(fields | changes))
