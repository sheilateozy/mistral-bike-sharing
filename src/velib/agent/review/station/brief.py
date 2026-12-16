"""The station run's brief: every fact code hands it, under the heading "Context".

Times are Paris times only. An hour is written by its Paris start and end, such as
"14:00-15:00". Forecast numbers are shown to one decimal; chances as whole percents.
"""

from collections.abc import Sequence

from velib.agent.review.station.facts import (
    AnomalyFacts,
    Direction,
    EarlierAnswer,
    StationFacts,
    StationState,
    WeatherHour,
)

_DIRECTION_WORDS: dict[Direction, tuple[str, str]] = {
    "add_bikes": ("add", "add bikes"),
    "remove_bikes": ("remove", "remove bikes"),
}
_ANOMALY_WORDS = {
    "quiet": "It went quiet: over the last 3 hours, its real trips (pick-ups plus returns) fell "
    "to or below the bottom of Timestral's range.",
    "surge": "It had a surge: over the last 3 hours, its real pick-ups rose above the top of "
    "Timestral's range.",
}


def _span(paris_start: str) -> str:
    """The hour that starts at `paris_start`, such as "14:00-15:00"."""
    hour, minutes = paris_start.split(":")
    return f"{paris_start}-{(int(hour) + 1) % 24:02d}:{minutes}"


def _number(value: float | None) -> str:
    """A forecast or usual number to one decimal; "not known" for None."""
    return "not known" if value is None else f"{value:.1f}"


def _known(value: object) -> str:
    """A whole number or a text as it is; "not known" for None."""
    return "not known" if value is None else str(value)


def _yes_no(value: bool | None) -> str:
    """A flag in words."""
    return "not known" if value is None else ("yes" if value else "no")


def _table(header: Sequence[str], rows: Sequence[Sequence[str]]) -> str:
    """A Markdown table."""
    lines = [header, ["---"] * len(header), *rows]
    return "\n".join("| " + " | ".join(line) + " |" for line in lines)


def _move_words(direction: Direction | None, bikes_needed: int, by_when: str | None) -> str:
    """A move in words: "remove 6 bikes by 15:00", "add 2 bikes now" or "no move"."""
    if bikes_needed == 0 or direction is None:
        if direction is None:
            return "no move"
        return f"no move ({_DIRECTION_WORDS[direction][1]}, but no number of bikes helps)"
    when = "now" if by_when == "now" else f"by {by_when}"
    return f"{_DIRECTION_WORDS[direction][0]} {bikes_needed} bikes {when}"


def _why(facts: StationFacts) -> str:
    """Why the station got a run."""
    reasons = []
    if facts.on_need_list:
        reasons.append("it is on the need list")
    if facts.anomaly_fired:
        reasons.append("an anomaly fired here")
    return ", and ".join(reasons)


def _steps(facts: StationFacts) -> str:
    """Timestral's chances and forecasts for the next 3 hours, and the usual riders."""
    chances = _table(
        [
            "Hour",
            "Chance full",
            "Chance empty",
            "Bikes low (0.10)",
            "Bikes middle (0.50)",
            "Bikes high (0.90)",
        ],
        [
            [
                _span(step.paris_start),
                f"{step.chance_full:.0%}",
                f"{step.chance_empty:.0%}",
                _number(step.bikes.low),
                _number(step.bikes.middle),
                _number(step.bikes.high),
            ]
            for step in facts.steps
        ],
    )
    # The averages are what code sized its move on: shown only when it proposed one.
    sized = facts.on_need_list
    riders = _table(
        [
            "Hour",
            "Pick-ups low",
            "Pick-ups middle",
            "Pick-ups high",
            *(["Pick-ups average"] if sized else []),
            "Returns low",
            "Returns middle",
            "Returns high",
            *(["Returns average"] if sized else []),
            "Usual pick-ups",
            "Usual returns",
        ],
        [
            [
                _span(step.paris_start),
                _number(step.pickups.low),
                _number(step.pickups.middle),
                _number(step.pickups.high),
                *([_number(step.pickups_average)] if sized else []),
                _number(step.returns.low),
                _number(step.returns.middle),
                _number(step.returns.high),
                *([_number(step.returns_average)] if sized else []),
                _number(step.usual_pickups),
                _number(step.usual_returns),
            ]
            for step in facts.steps
        ],
    )
    average = (
        ", and the average over all 21 levels that the proposed move was sized on" if sized else ""
    )
    return (
        "## The next 3 hours\n\n"
        "Timestral's chance that the station is full, and that it is empty, at the end of each "
        "hour, and its forecast of the bike count then, at three levels: low (0.10), middle "
        "(0.50) and high (0.90). A wide gap between low and high means Timestral is unsure.\n\n"
        f"{chances}\n\n"
        f"Timestral's forecast of pick-ups and returns in each hour, at the same three "
        f"levels{average}, and the usual pick-ups and returns for that hour and kind of day, "
        "from the averages approach.\n\n"
        f"{riders}"
    )


def _state(state: StationState) -> str:
    """The station's own flags."""
    return (
        "## The station's state\n\n"
        f"- Renting: {_yes_no(state.renting)}\n"
        f"- Taking returns: {_yes_no(state.returning)}\n"
        f"- Installed: {_yes_no(state.installed)}\n"
        f"- Marked dead: {_yes_no(state.dead)}\n"
        f"- Hours since its last pick-up or return: {_known(state.hours_since_last_trip)}"
    )


def _weather(weather: Sequence[WeatherHour]) -> str:
    """The weather forecast for the next 3 hours."""
    if not weather:
        return "## The weather\n\nNo weather forecast is available for these hours."
    table = _table(
        ["Hour", "Weather", "Rain (mm)", "Temperature (°C)", "Wind (km/h)"],
        [
            [
                _span(hour.paris_start),
                hour.words,
                _number(hour.rain_mm),
                _number(hour.temperature_c),
                _number(hour.wind_kmh),
            ]
            for hour in weather
        ],
    )
    return f"## The weather\n\nThe forecast for the next 3 hours.\n\n{table}"


def _earlier(earlier: Sequence[EarlierAnswer]) -> str:
    """Every answer saved for the station in the last 6 hours, oldest first."""
    if not earlier:
        return "## Earlier answers for this station\n\nNone in the last 6 hours."
    blocks = []
    for answer in earlier:
        move = _move_words(answer.direction, answer.bikes_needed, answer.by_when)
        lines = [
            f"### {answer.paris_time}",
            "",
            f"- Move: {answer.decision}: {move}",
            f"- Reason: {answer.reason}",
        ]
        lines += [f"- Report: {report.kind}: {report.reason}" for report in answer.reports]
        blocks.append("\n".join(lines))
    # Only the newest answer's note: each run rewrites the note from the one before.
    newest = earlier[-1]
    if newest.note_for_next_run:
        blocks.append(f"Your note from {newest.paris_time}: {newest.note_for_next_run}")
    return (
        "## Earlier answers for this station\n\n"
        "Every answer saved for this station in the last 6 hours, oldest first, then the note "
        "you left yourself in the newest one. With keep, the move shown is the proposed move then. You "
        "can't see what the operator did with this advice.\n\n" + "\n\n".join(blocks)
    )


def _anomaly(anomaly: AnomalyFacts) -> str:
    """The anomaly, and each of the 3 hours that just ended."""
    table = _table(
        [
            "Hour",
            "Pick-ups",
            "Pick-ups low (0.05)",
            "Pick-ups middle (0.50)",
            "Pick-ups high (0.95)",
            "Usual pick-ups",
            "Returns",
            "Returns low (0.05)",
            "Returns middle (0.50)",
            "Returns high (0.95)",
            "Usual returns",
            "Bikes at the end",
            "Free docks at the end",
            "Minutes full",
            "Minutes empty",
        ],
        [
            [
                _span(hour.paris_start),
                str(hour.pickups),
                _number(hour.forecast_pickups.low),
                _number(hour.forecast_pickups.middle),
                _number(hour.forecast_pickups.high),
                _number(hour.usual_pickups),
                str(hour.returns),
                _number(hour.forecast_returns.low),
                _number(hour.forecast_returns.middle),
                _number(hour.forecast_returns.high),
                _number(hour.usual_returns),
                _known(hour.bikes),
                _known(hour.free_docks),
                str(hour.minutes_full),
                str(hour.minutes_empty),
            ]
            for hour in anomaly.hours
        ],
    )
    return (
        "## The anomaly\n\n"
        f"An anomaly fired at this station. {_ANOMALY_WORDS[anomaly.kind]} The range comes "
        "from Timestral's forecast made before those hours began.\n\n"
        "For each of the last 3 hours: the real pick-ups and returns, Timestral's forecast of "
        "them at levels 0.05, 0.50 and 0.95, the usual pick-ups and returns, the bikes and free "
        "docks at the end of the hour, and the minutes the station spent full and empty.\n\n"
        f"{table}"
    )


def _ordinal(number: int) -> str:
    """An arrondissement's number as said: "1st", "2nd", "3rd", "4th" up to "20th"."""
    return f"{number}{ {1: 'st', 2: 'nd', 3: 'rd'}.get(number, 'th') }"


def _where(facts: StationFacts) -> list[str]:
    """The station's arrondissement and its place, each only when known."""
    lines = []
    if facts.arrondissement is not None:
        lines.append(f"- Arrondissement: {_ordinal(facts.arrondissement)}")
    if facts.latitude is not None and facts.longitude is not None:
        lines.append(f"- Latitude, longitude: {facts.latitude:.5f}, {facts.longitude:.5f}")
    return lines


def proposal_words(facts: StationFacts) -> str:
    """Code's proposal in words, such as "remove 6 bikes by 15:00"; "no move" for an anomaly only."""
    if not facts.on_need_list:
        return "no move"
    proposal = facts.proposal
    return _move_words(proposal.direction, proposal.bikes_needed, proposal.by_when)


def render_brief(facts: StationFacts) -> str:
    """The whole "Context" for one run, in plain text and Markdown tables."""
    station = "\n".join(
        [
            "## The station\n",
            f"- Station id: {facts.station_id}",
            f"- Name: {facts.name}",
            *_where(facts),
            f"- Bikes now: {facts.bikes_now}",
            f"- Docks: {facts.docks} (free docks now: {facts.docks - facts.bikes_now})",
        ]
    )
    sections = [
        "# Context",
        f"It is {facts.paris_time} in Paris on {facts.paris_date}, a {facts.day_kind}.",
        f"Why this station has a run: {_why(facts)}.",
        station,
        f"## The proposed move\n\nThe proposed move: {proposal_words(facts)}.",
        _steps(facts),
        _state(facts.state),
        _weather(facts.weather),
        _earlier(facts.earlier),
    ]
    if facts.anomaly is not None:
        sections.append(_anomaly(facts.anomaly))
    return "\n\n".join(sections) + "\n"
