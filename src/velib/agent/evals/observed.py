"""The observed-only score: did a need list flag the real troubles, with no rider estimate?

Everything here is read off the real counts, so no hidden rider is ever guessed.

- A real trouble: an hour with 5 or more minutes empty (or full), straight after an
  hour with fewer than 5. Both hours must be fit to score, and the trouble's hour must
  start at a clock whose 2 clocks before are in the run too, so every list had its 3
  chances to flag it.
- A flag: a listed station with a need above 0 (a need of 0 sends no van), or, for
  "listed at all", any listed station with a direction.
- Caught: a flag in the matching direction (add bikes for empty, remove for full) at
  the trouble's own clock or one of the 2 before it, so the hour is inside the 3 the
  flag looked at. The lead is the trouble's start minus the earliest such clock, in
  whole hours (0, 1 or 2). "Caught ahead" needs a lead of 1 hour or more: a flag at
  the trouble's own clock leaves under an hour to act.
- A false flag: fewer than 5 minutes stuck on the flag's side over its 3 hours. If a
  real van moved bikes the way the flag asked inside those hours, it is counted apart.
  A flag whose 3 hours aren't all fit to score is left out.
- The stuck share: of the minutes stuck in the 3 hours after each clock at every
  station, the share on the flagged side of flagged stations. An hour sits in the
  windows of 3 clocks, so its minutes count 3 times on both sides of the share.

Ranges come from resampling whole Paris days; a paired difference resamples the days
of both lists together.
"""

import dataclasses
import datetime
import statistics
import zoneinfo
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Final

from velib.agent.evals import stats

PARIS: Final = zoneinfo.ZoneInfo("Europe/Paris")
STUCK_MINUTES: Final = 5
STEPS: Final = 3
HOUR: Final = datetime.timedelta(hours=1)


@dataclasses.dataclass(frozen=True)
class Hour:
    """One station-hour fit to score: minutes empty and full, and bikes vans brought and took."""

    empty: int
    full: int
    truck_in: int
    truck_out: int

    def stuck(self, direction: str) -> int:
        """Minutes stuck on the side a move in `direction` would fix: empty for adding."""
        return self.empty if direction == "add_bikes" else self.full


# Station-hours fit to score, by (station, hour END); an hour not fit is absent.
type Hours = Mapping[tuple[int, datetime.datetime], Hour]


@dataclasses.dataclass(frozen=True)
class Listed:
    """One station on a need list: its direction (None if none) and its number of bikes."""

    station_id: int
    direction: str | None
    bikes: int


# Each clock's list, in the list's own order.
type Lists = Mapping[datetime.datetime, Sequence[Listed]]


@dataclasses.dataclass(frozen=True)
class Trouble:
    """A real trouble: the move that fixes it and the START of the hour it began in."""

    station_id: int
    direction: str
    start: datetime.datetime


@dataclasses.dataclass(frozen=True)
class DayCounts:
    """One Paris day's counts for one list. `leads` holds each caught trouble's lead in hours."""

    troubles: int
    caught: int
    caught_ahead: int
    leads: list[int]
    flags: int
    flags_true: int
    flags_false: int
    flags_van: int
    flags_unscored: int
    clocks: int
    stuck_minutes: int
    stuck_listed: int


def troubles(
    hours: Hours, stations: Sequence[int], clocks: Sequence[datetime.datetime]
) -> list[Trouble]:
    """Every real trouble whose hour starts at a clock with its 2 clocks before in the run."""
    run = set(clocks)
    found = []
    for start in sorted(run):
        if start - HOUR not in run or start - 2 * HOUR not in run:
            continue
        for station_id in stations:
            now, before = hours.get((station_id, start + HOUR)), hours.get((station_id, start))
            if now is None or before is None:
                continue
            for direction in ("add_bikes", "remove_bikes"):
                if now.stuck(direction) >= STUCK_MINUTES > before.stuck(direction):
                    found.append(Trouble(station_id, direction, start))
    return found


def flags(lists: Lists, *, need_above_0: bool = True) -> dict[datetime.datetime, list[Listed]]:
    """Each clock's flags, in list order: listed with a direction and, by default, a need above 0."""
    return {
        clock: [one for one in listed if one.direction and (one.bikes > 0 or not need_above_0)]
        for clock, listed in lists.items()
    }


def matched(first: Lists, second: Lists) -> tuple[dict[datetime.datetime, list[Listed]], ...]:
    """Both lists cut at each clock to the shorter one's length, each by its own order."""
    clocks = sorted({*first, *second})
    length = {clock: min(len(first.get(clock, ())), len(second.get(clock, ()))) for clock in clocks}
    return tuple(
        {clock: list(listed.get(clock, ()))[: length[clock]] for clock in clocks}
        for listed in (first, second)
    )


def count(
    flagged: Lists,
    hours: Hours,
    stations: Sequence[int],
    clocks: Sequence[datetime.datetime],
    found: Sequence[Trouble],
) -> dict[datetime.date, DayCounts]:
    """One list's counts per Paris day: troubles by the day they start, flags by their clock's."""
    days: dict[datetime.date, dict[str, Any]] = {}

    def day_of(moment: datetime.datetime) -> dict[str, Any]:
        empty = {field.name: 0 for field in dataclasses.fields(DayCounts)} | {"leads": []}
        return days.setdefault(moment.astimezone(PARIS).date(), empty)

    for clock in clocks:
        day_of(clock)
    for trouble in found:
        _count_trouble(day_of(trouble.start), trouble, flagged)
    for clock in clocks:
        _count_clock(day_of(clock), clock, flagged.get(clock, ()), hours, stations)
    return {day: DayCounts(**counts) for day, counts in sorted(days.items())}


def _count_trouble(counts: dict[str, Any], trouble: Trouble, flagged: Lists) -> None:
    """Add one trouble, and whether a matching flag in its 3 clocks caught it, with what lead."""
    counts["troubles"] += 1
    leads = [
        back
        for back in range(STEPS)
        if any(
            one.station_id == trouble.station_id and one.direction == trouble.direction
            for one in flagged.get(trouble.start - back * HOUR, ())
        )
    ]
    if leads:
        counts["caught"] += 1
        counts["leads"].append(max(leads))
        counts["caught_ahead"] += max(leads) >= 1


def _count_clock(
    counts: dict[str, Any],
    clock: datetime.datetime,
    flagged: Sequence[Listed],
    hours: Hours,
    stations: Sequence[int],
) -> None:
    """Add one clock: the stuck minutes of its 3 hours, and each of its flags."""
    counts["clocks"] += 1
    ends = [clock + step * HOUR for step in range(1, STEPS + 1)]
    listed = {(one.station_id, one.direction) for one in flagged}
    for station_id in stations:
        for direction in ("add_bikes", "remove_bikes"):
            minutes = sum(
                hour.stuck(direction)
                for end in ends
                if (hour := hours.get((station_id, end))) is not None
            )
            counts["stuck_minutes"] += minutes
            counts["stuck_listed"] += minutes if (station_id, direction) in listed else 0
    for one in flagged:
        window = [hours.get((one.station_id, end)) for end in ends]
        seen = [hour for hour in window if hour is not None]
        if one.direction is None or len(seen) < len(window):
            counts["flags_unscored"] += 1
        else:
            counts["flags"] += 1
            counts[_verdict(one.direction, seen)] += 1


def _verdict(direction: str, window: Sequence[Hour]) -> str:
    """flags_true with 5 or more minutes stuck on the flag's side; flags_van if a van helped; else false."""
    if sum(hour.stuck(direction) for hour in window) >= STUCK_MINUTES:
        return "flags_true"
    vans = sum(hour.truck_in if direction == "add_bikes" else hour.truck_out for hour in window)
    return "flags_van" if vans else "flags_false"


# Each share: its numerator and denominator from a list of day counts.
_SHARES: Final[dict[str, tuple[Callable[[DayCounts], int], Callable[[DayCounts], int]]]] = {
    "catch_rate": (lambda day: day.caught, lambda day: day.troubles),
    "caught_ahead_rate": (lambda day: day.caught_ahead, lambda day: day.troubles),
    "precision": (lambda day: day.flags_true, lambda day: day.flags),
    "false_flags_per_clock": (lambda day: day.flags_false, lambda day: day.clocks),
    "flags_per_clock": (lambda day: day.flags, lambda day: day.clocks),
    "stuck_share": (lambda day: day.stuck_listed, lambda day: day.stuck_minutes),
}


def _share(name: str, days: Sequence[DayCounts]) -> float | None:
    """Share `name` (a key of `_SHARES`) over the days pooled, or None with nothing to divide by."""
    top, bottom = _SHARES[name]
    under = sum(bottom(day) for day in days)
    return sum(top(day) for day in days) / under if under else None


def summarise(by_day: Mapping[datetime.date, DayCounts]) -> dict[str, Any]:
    """Totals, each share with its 95% range over days, and the median lead of caught troubles."""
    days = list(by_day.values())
    summary: dict[str, Any] = {
        "days": len(days),
        **{
            field: sum(getattr(day, field) for day in days)
            for field in ("troubles", "caught", "caught_ahead", "flags", "flags_true",
                          "flags_false", "flags_van", "flags_unscored", "clocks")
        },
    }  # fmt: skip
    for name in _SHARES:
        found = stats.resampled_range(days, lambda picked, name=name: _share(name, picked))
        summary[name] = {
            "value": _share(name, days),
            "low": found[0] if found else None,
            "high": found[1] if found else None,
        }
    leads = [lead for day in days for lead in day.leads]
    summary["median_lead_hours"] = statistics.median(leads) if leads else None
    return summary


def paired(
    first: Mapping[datetime.date, DayCounts], second: Mapping[datetime.date, DayCounts]
) -> dict[str, Any]:
    """`first` minus `second` for each share, on the days both have, resampled together.

    `days_higher` and `days_lower` count the days on which `first`'s own share is above
    or below `second`'s.
    """
    both = [(first[day], second[day]) for day in sorted(first.keys() & second.keys())]
    found: dict[str, Any] = {}
    for name in _SHARES:

        def gap(picked: Sequence[tuple[DayCounts, DayCounts]], name: str = name) -> float | None:
            one = _share(name, [pair[0] for pair in picked])
            two = _share(name, [pair[1] for pair in picked])
            return None if one is None or two is None else one - two

        each = [gap([pair]) for pair in both]
        span = stats.resampled_range(both, gap)
        found[name] = {
            "difference": gap(both),
            "low": span[0] if span else None,
            "high": span[1] if span else None,
            "days_higher": sum(value is not None and value > 0 for value in each),
            "days_lower": sum(value is not None and value < 0 for value in each),
        }
    return found
