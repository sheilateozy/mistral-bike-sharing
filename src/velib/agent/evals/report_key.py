"""The agent's reports against the answer key (spec, "The comparison"): plain code, no model.

Everything is in Paris clock hours of the day, each named by its start (0 to 23). A run
at a clock covers hours by its report's kind:

- unusual_demand, ordinary and unexplained explain an anomaly, which is about the 3
  hours before the clock: those 3 hours and the clock's own hour;
- every other kind: the hour before the clock, the newest the agent saw, and the
  clock's own hour.

The same kind in runs at clocks one hour apart is one report over all their hours. A
report of a key kind is right when the key has that kind at the station in hours that
overlap it, and wrong when it doesn't. ordinary and unexplained are right when no
problem of the key overlaps them. When the matching problem is unsure, the verdict is
unsure, never right or wrong.

A problem is missed only when the agent ran there during it (the run's hours for that
kind overlap it), at or after `visible_from`, and no such run reported its kind;
unusual_demand counts only runs where an anomaly fired, as only those may file it. A
problem with no `visible_from` is listed as not seeable and never missed; an unsure
one is counted apart. A report of a dropped kind, from an old answer, is left out.
"""

import dataclasses
import datetime
import zoneinfo
from collections.abc import Sequence
from typing import Final

from velib.agent.evals.answer_key import DROPPED_KINDS, KINDS, AnswerKey, Problem

PARIS: Final = zoneinfo.ZoneInfo("Europe/Paris")
# The kinds that explain an anomaly, and the hours before the clock they cover.
ANOMALY_KINDS: Final = ("unusual_demand", "ordinary", "unexplained")
ANOMALY_HOURS: Final = 3
OTHER_HOURS: Final = 1


@dataclasses.dataclass(frozen=True)
class StationRun:
    """One run of the agent at the station: its clock, whether an anomaly fired, its reports' kinds."""

    clock: datetime.datetime
    anomaly_fired: bool
    reports: tuple[str, ...]


@dataclasses.dataclass(frozen=True)
class Report:
    """One report, merged over runs in hours that follow each other, with its verdict."""

    kind: str
    from_hour: str
    until_hour: str
    verdict: str


@dataclasses.dataclass(frozen=True)
class Scored:
    """The station-day's reports with their verdicts, and the key's problems the agent missed."""

    reports: list[Report]
    missed_problems: list[Problem]
    missed_unsure: list[Problem]
    not_seeable: list[Problem]

    @property
    def right(self) -> int:
        """Reports that were right."""
        return self._count("right")

    @property
    def wrong(self) -> int:
        """Reports that were wrong."""
        return self._count("wrong")

    @property
    def unsure(self) -> int:
        """Reports whose matching problem the key is unsure of: counted apart."""
        return self._count("unsure")

    @property
    def missed(self) -> int:
        """Sure problems the agent could have seen in a run there and didn't report."""
        return len(self.missed_problems)

    @property
    def value(self) -> float | None:
        """The share of right reports among those judged right or wrong; None with none."""
        judged = self.right + self.wrong
        return self.right / judged if judged else None

    def _count(self, verdict: str) -> int:
        """How many reports have `verdict`."""
        return sum(report.verdict == verdict for report in self.reports)


def compare(key: AnswerKey, runs: Sequence[StationRun], day: datetime.date) -> Scored:
    """Score the reports of the station's `runs` on the Paris `day` against `key`."""
    hours = {
        run: run.clock.astimezone(PARIS).hour
        for run in runs
        if run.clock.astimezone(PARIS).date() == day
    }
    reports = [
        Report(kind, _name(first), _name(last), _verdict(key, kind, first, last))
        for kind, first, last in _merged(hours)
    ]
    missed, missed_unsure, not_seeable = [], [], []
    for problem in key.problems:
        if problem.visible_from is None:
            not_seeable.append(problem)
        elif _missed(problem, hours):
            (missed if problem.certainty == "sure" else missed_unsure).append(problem)
    return Scored(reports, missed, missed_unsure, not_seeable)


def _covered(kind: str, hour: int) -> tuple[int, int]:
    """The first and last hour a report of `kind` at the clock `hour` covers."""
    before = ANOMALY_HOURS if kind in ANOMALY_KINDS else OTHER_HOURS
    return max(hour - before, 0), hour


def _merged(hours: dict[StationRun, int]) -> list[tuple[str, int, int]]:
    """Each kind's reports, runs at clocks one hour apart made one: (kind, first, last hour)."""
    by_kind: dict[str, list[int]] = {}
    for run, hour in hours.items():
        for kind in dict.fromkeys(run.reports):
            if kind in DROPPED_KINDS:
                continue
            by_kind.setdefault(kind, []).append(hour)
    merged = []
    for kind, clocks in by_kind.items():
        clocks = sorted(set(clocks))
        start = previous = clocks[0]
        for hour in [*clocks[1:], None]:
            if hour is not None and hour == previous + 1:
                previous = hour
                continue
            merged.append((kind, _covered(kind, start)[0], previous))
            if hour is not None:
                start = previous = hour
    return sorted(merged, key=lambda one: (one[1], one[0]))


def _overlaps(problem: Problem, first: int, last: int) -> bool:
    """Whether `problem` shares an hour with `first` to `last`."""
    return _hour(problem.from_hour) <= last and _hour(problem.until_hour) >= first


def _verdict(key: AnswerKey, kind: str, first: int, last: int) -> str:
    """Right, wrong or unsure, for one merged report."""
    there = [problem for problem in key.problems if _overlaps(problem, first, last)]
    if kind in KINDS:
        same = [problem for problem in there if problem.kind == kind]
        if any(problem.certainty == "sure" for problem in same):
            return "right"
        return "unsure" if same else "wrong"
    # ordinary or unexplained: right when nothing was wrong there.
    if any(problem.certainty == "sure" for problem in there):
        return "wrong"
    return "unsure" if there else "right"


def _missed(problem: Problem, hours: dict[StationRun, int]) -> bool:
    """Whether a run there during `problem`, once it could be seen, left its kind unreported."""
    seen_from = _hour(problem.visible_from or "")
    could = [
        run
        for run, hour in hours.items()
        if hour >= seen_from
        and _overlaps(problem, *_covered(problem.kind, hour))
        and (problem.kind != "unusual_demand" or run.anomaly_fired)
    ]
    return bool(could) and not any(problem.kind in run.reports for run in could)


def _hour(name: str) -> int:
    """The hour of a name such as 09:00."""
    return int(name[:2])


def _name(hour: int) -> str:
    """The name of an hour, such as 09:00."""
    return f"{hour:02d}:00"
