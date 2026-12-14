"""Add up the scored rows into a summary, and write it as CSV, JSON and a short Markdown report."""

import collections
import csv
import dataclasses
import datetime
import itertools
import json
import math
import pathlib
import statistics
from collections.abc import Callable, Iterable, Sequence
from typing import Any, Final

from velib.agent.evals import stats

type Row = dict[str, Any]

PERIODS: Final = ("dev", "held_out", "after")
# The ladder, on the same decided station-hours: the day as it happened (real vans kept in)
# is the starting point, no move a second reference, hindsight the ceiling; rung 1 is
# averages, rung 2 code, rung 3 the agent.
RUNGS: Final = ("as_it_happened", "no_move", "averages", "code", "agent", "hindsight")
# The ladder's paired steps: (name, the higher rung, the one below it).
STEPS: Final = (
    ("code_minus_averages", "code", "averages"),
    ("agent_minus_code", "agent", "code"),
)
# Mean differences, in riders per decision and per changed decision, to size a sample for.
EFFECTS: Final = (0.1, 0.25, 0.5)
# Up to this many decisions, the report lists each one.
LIST_ALL_UP_TO: Final = 60
_GROUPS: Final[dict[str, Callable[[Row], bool]]] = {
    "all": lambda row: True,
    "keeps": lambda row: row["decision"] == "keep",
    "changes": lambda row: row["decision"] == "change",
    "direction_flips": lambda row: row["direction_flip"],
    "fallbacks": lambda row: row["decision"] == "fallback",
    "truck_helped": lambda row: row["truck_helped"],
    "no_truck": lambda row: not row["truck_helped"],
}


@dataclasses.dataclass(frozen=True)
class Scored:
    """Every scored row of one label, one list per results file.

    `decisions`: per decision, estimate and rung. `averages`: per station on the
    averages list. `days`: per station's whole Paris day. `deadlines`: per station,
    clock and rung. `every`: per station of the job (picked or not) and clock.
    """

    decisions: list[Row]
    averages: list[Row]
    days: list[Row]
    deadlines: list[Row]
    every: list[Row]


def write_files(out_dir: pathlib.Path, summary: dict[str, Any], scored: Scored) -> None:
    """Write the results tables and the report into `out_dir`, making it if needed."""
    out_dir.mkdir(parents=True, exist_ok=True)
    write_csv(out_dir / "decisions.csv", scored.decisions)
    write_csv(out_dir / "averages.csv", scored.averages)
    write_csv(out_dir / "whole_day.csv", scored.days)
    write_csv(out_dir / "all_stations.csv", scored.every)
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2, default=str) + "\n")
    (out_dir / "report.md").write_text(markdown(summary, scored.decisions))


def write_csv(path: pathlib.Path, rows: Sequence[Row]) -> None:
    """Write `rows` as CSV; the columns are every key in the order first seen."""
    columns = list(dict.fromkeys(key for row in rows for key in row))
    with path.open("w", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)


def _share(part: float, whole: float) -> float | None:
    """`part` over `whole`, or None when the ceiling is 0 (nothing could be saved)."""
    return part / whole if whole else None


def _by_decision(rows: Iterable[Row], fill: str) -> dict[tuple[str, int], dict[str, Row]]:
    """Scored rows of one estimate, as decision -> rung -> row."""
    found: dict[tuple[str, int], dict[str, Row]] = collections.defaultdict(dict)
    for row in rows:
        if row["scored"] and row["fill"] == fill:
            found[row["clock"], row["station_id"]][row["rung"]] = row
    return found


EVERY_RUNG: Final = ("no_move", "code", "agent", "averages")


def _every_summary(every: Sequence[Row], fill: str) -> dict[str, Any]:
    """Every rung on every station of the job at every clock: the fair comparison across lists.

    A station a rung didn't pick gets no move from it, so all rungs are scored on the
    same station-hours. Paired differences against code are grouped by Paris day.
    """
    rows = [row for row in every if row["fill"] == fill]
    scored = [row for row in rows if row["scored"]]
    days = sorted({row["paris_date"] for row in scored})
    versus = {}
    for rung in ("no_move", "agent", "averages"):
        by_day: dict[datetime.date, list[float]] = collections.defaultdict(list)
        for row in scored:
            by_day[datetime.date.fromisoformat(row["paris_date"])].append(row[rung] - row["code"])
        versus[rung] = dataclasses.asdict(stats.paired(by_day))
    no_move = sum(row["no_move"] for row in scored)
    return {
        "station_hours": len(rows),
        "scored": len(scored),
        "not_scored": dict(
            collections.Counter(row["why_not_scored"] for row in rows if not row["scored"])
        ),
        "rungs": {
            rung: {
                "turned_away": round(sum(row[rung] for row in scored), 6),
                "riders_saved": round(no_move - sum(row[rung] for row in scored), 6),
            }
            for rung in EVERY_RUNG
        },
        "per_day": [
            {"paris_date": day}
            | {
                rung: round(sum(row[rung] for row in scored if row["paris_date"] == day), 6)
                for rung in EVERY_RUNG
            }
            for day in days
        ],
        "versus_code": versus,
    }


def _fill_summary(
    decisions: Sequence[Row],
    averages: Sequence[Row],
    days: Sequence[Row],
    every: Sequence[Row],
    fill: str,
) -> dict[str, Any]:
    """Everything one estimate of hidden riders says, for one period."""
    decided = _by_decision(decisions, fill)
    ceiling = sum(rungs["hindsight"]["saved_vs_real_day"] for rungs in decided.values())
    rung_summary = {}
    for rung in RUNGS:
        rows = [rungs[rung] for rungs in decided.values()]
        saved = sum(row["riders_saved"] for row in rows)
        rung_summary[rung] = {
            "saved_vs_real_day": round(sum(row["saved_vs_real_day"] for row in rows), 6),
            "decisions": len(rows),
            "turned_away": round(sum(row["turned_away"] for row in rows), 6),
            "no_bike": round(sum(row["no_bike"] for row in rows), 6),
            "no_dock": round(sum(row["no_dock"] for row in rows), 6),
            "riders_saved": round(saved, 6),
            "saved_per_decision": round(saved / len(rows), 6) if rows else None,
            "share_of_ceiling": _share(sum(row["saved_vs_real_day"] for row in rows), ceiling),
        }
    # The averages rung's own list: other stations than the decided ones, so no share of
    # the decided stations' hindsight; the all-stations side table compares it fairly.
    listed = [row for row in averages if row["fill"] == fill]
    scored = [row for row in listed if row["scored"]]
    averages_saved = sum(row["riders_saved"] for row in scored)
    differences = {}
    for group, keep in _GROUPS.items():
        by_day: dict[datetime.date, list[float]] = collections.defaultdict(list)
        for rungs in decided.values():
            if keep(rungs["agent"]):
                by_day[datetime.date.fromisoformat(rungs["agent"]["paris_date"])].append(
                    rungs["agent"]["turned_away"] - rungs["code"]["turned_away"]
                )
        differences[group] = dataclasses.asdict(stats.paired(by_day))
    steps = {}
    for name, higher, lower in STEPS:
        step_by_day: dict[datetime.date, list[float]] = collections.defaultdict(list)
        for rungs in decided.values():
            step_by_day[datetime.date.fromisoformat(rungs[higher]["paris_date"])].append(
                rungs[higher]["turned_away"] - rungs[lower]["turned_away"]
            )
        day_signs = collections.Counter(_sign(sum(values)) for values in step_by_day.values())
        steps[name] = dataclasses.asdict(stats.paired(step_by_day)) | {
            "days_better": day_signs[-1],
            "days_worse": day_signs[1],
            "days_same": day_signs[0],
        }
    steps_by = {
        name: {
            key: _split(decided.values(), higher, lower, key)
            for key in ("paris_hour", "station_id")
        }
        for name, higher, lower in STEPS
    }
    whole = [row for row in days if row["fill"] == fill and row["scored"]]
    return {
        "rungs": rung_summary,
        "averages": {
            "listed": len(listed),
            "scored": len(scored),
            "no_move": round(sum(row["no_move"] for row in scored), 6),
            "turned_away": round(sum(row["turned_away"] for row in scored), 6),
            "riders_saved": round(averages_saved, 6),
        },
        "steps": steps,
        "steps_by": steps_by,
        "real_vans": {
            "station_hours": len(decided),
            "with_a_van": sum(bool(rungs["code"]["real_van"]) for rungs in decided.values()),
        },
        "agent_minus_code": differences,
        "all_stations": _every_summary(every, fill),
        "whole_day": {
            "station_days": len(whole),
            **{
                rung: round(sum(row[rung] for row in whole), 6)
                for rung in ("no_move", "code", "agent", "averages")
            },
        },
    }


def _split(
    decided: Iterable[dict[str, Row]], higher: str, lower: str, key: str
) -> dict[str, dict[str, Any]]:
    """One step's differences (higher rung minus lower) grouped by `key`, such as the hour."""
    groups: dict[str, list[float]] = collections.defaultdict(list)
    for rungs in decided:
        groups[str(rungs[higher][key])].append(
            rungs[higher]["turned_away"] - rungs[lower]["turned_away"]
        )
    return {
        group: {
            "decisions": len(values),
            "mean": statistics.fmean(values),
            "better": sum(_sign(value) < 0 for value in values),
            "worse": sum(_sign(value) > 0 for value in values),
            "same": sum(_sign(value) == 0 for value in values),
        }
        for group, values in sorted(groups.items(), key=lambda item: int(item[0]))
    }


def _sample_size(decisions: Sequence[Row], fill: str) -> dict[str, Any]:
    """How many decisions would be needed to see a real difference between agent and code.

    From this run: the share of decisions the agent changed, p, and the mean and spread
    of agent-minus-code over those changes, mu and s. The spread of a single
    difference, changed or not, is then sqrt(p (s^2 + mu^2) - (p mu)^2). Needs 2 changes.
    """
    decided = _by_decision(decisions, fill)
    changes = [
        rungs["agent"]["turned_away"] - rungs["code"]["turned_away"]
        for rungs in decided.values()
        if rungs["agent"]["decision"] == "change"
    ]
    if len(changes) < 2 or not decided:
        return {"changes": len(changes), "note": "fewer than 2 changes: no spread to size from"}
    share = len(changes) / len(decided)
    mean, spread = statistics.fmean(changes), statistics.stdev(changes)
    per_decision = math.sqrt(max(share * (spread**2 + mean**2) - (share * mean) ** 2, 0.0))
    return {
        "changes": len(changes),
        "change_share": share,
        "change_mean": mean,
        "change_sd": spread,
        "decision_sd": per_decision,
        "changes_needed": {
            str(effect): stats.decisions_needed(sd=spread, effect=effect) for effect in EFFECTS
        },
        "decisions_needed": {
            str(effect): stats.decisions_needed(sd=per_decision, effect=effect)
            for effect in EFFECTS
        }
        if per_decision
        else {},
    }


_COMPARED: Final = ("no_move", "averages", "code", "agent")
_PAIRS: Final = {
    "agent_vs_code": ("agent", "code"),
    "code_vs_averages": ("code", "averages"),
    "code_vs_no_move": ("code", "no_move"),
    "agent_vs_no_move": ("agent", "no_move"),
}


def _sign(value: float) -> int:
    """-1, 0 or 1; differences this close to 0 are 0."""
    return 0 if abs(value) < 1e-9 else (1 if value > 0 else -1)


def _total_order(totals: dict[str, float]) -> str:
    """The rungs from fewest riders turned away to most, ties joined by `=`."""
    ranked = sorted(totals, key=lambda rung: (round(totals[rung], 6), _COMPARED.index(rung)))
    text = ranked[0]
    for before, rung in itertools.pairwise(ranked):
        text += (" = " if _sign(totals[rung] - totals[before]) == 0 else " < ") + rung
    return text


def _order(decisions: Sequence[Row], fills: Sequence[str]) -> dict[str, Any]:
    """Whether no move, code and the agent keep their order under every hidden-rider estimate.

    In total: the rungs ranked by riders turned away. Per decision: for each pair of
    rungs, how many decisions have the same sign of the difference as under the main
    estimate (`fills[0]`), and how many another. Only decisions scored under both
    estimates are compared: one the 15-minute replay can't score (a missing quarter)
    may still be scored in hours.
    """
    main = _by_decision(decisions, fills[0])
    main_order = _total_order(
        {rung: sum(rungs[rung]["turned_away"] for rungs in main.values()) for rung in _COMPARED}
    )
    found = {}
    for fill in fills:
        decided = _by_decision(decisions, fill)
        order = _total_order(
            {
                rung: sum(rungs[rung]["turned_away"] for rungs in decided.values())
                for rung in _COMPARED
            }
        )
        both = [(rungs, main[key]) for key, rungs in decided.items() if key in main]
        pairs = {}
        for name, (first, second) in _PAIRS.items():
            same = sum(
                _sign(rungs[first]["turned_away"] - rungs[second]["turned_away"])
                == _sign(there[first]["turned_away"] - there[second]["turned_away"])
                for rungs, there in both
            )
            pairs[name] = {"same_sign": same, "other_sign": len(both) - same}
        found[fill] = {
            "total_order": order,
            "same_total_order": order == main_order,
            "pairs": pairs,
        }
    return found


def summarise(label: str, scored: Scored, fills: Sequence[str]) -> dict[str, Any]:
    """The summary of one label, per period (development days, held-out week, later)."""
    summary: dict[str, Any] = {"label": label, "main_fill": fills[0]}
    for period in PERIODS:
        in_period = [row for row in scored.decisions if row["period"] == period]
        if not in_period:
            continue
        one = {
            (row["clock"], row["station_id"]): row for row in in_period if row["fill"] == fills[0]
        }
        deadline: dict[str, dict[str, int]] = {}
        for row in scored.deadlines:
            if row["period"] == period:
                totals = deadline.setdefault(row["rung"], collections.Counter())
                totals.update({key: value for key, value in row.items() if isinstance(value, int)})
        changes = [row for row in one.values() if row["decision"] == "change"]
        summary[period] = {
            "decisions": len(one),
            "clocks": len({clock for clock, _ in one}),
            "days": len({row["paris_date"] for row in one.values()}),
            "kinds": dict(collections.Counter(row["decision"] for row in one.values())),
            "not_scored": dict(
                collections.Counter(
                    row["why_not_scored"] for row in one.values() if not row["scored"]
                )
            ),
            "changes_citing_a_tool": {
                "changes": len(changes),
                "citing": sum(bool(row["cites_tool"]) for row in changes),
            },
            "deadline": {rung: dict(totals) for rung, totals in deadline.items()},
            "fills": {
                fill: _fill_summary(
                    in_period,
                    [row for row in scored.averages if row["period"] == period],
                    [row for row in scored.days if row["period"] == period],
                    [row for row in scored.every if row["period"] == period],
                    fill,
                )
                for fill in fills
            },
            "order": _order(in_period, fills),
            "sample_size": _sample_size(in_period, fills[0]),
        }
    return summary


def _number(value: float | None, digits: int = 1) -> str:
    """A number for a table, or a dash."""
    return "-" if value is None else f"{value:.{digits}f}"


def _percent(value: float | None) -> str:
    """A share as a percentage, or a dash."""
    return "-" if value is None else f"{100 * value:.0f}%"


def markdown(summary: dict[str, Any], decisions: Sequence[Row]) -> str:
    """A short plain report of the summary."""
    main = summary["main_fill"]
    lines = [f"# Move-decision eval: {summary['label']}", ""]
    lines += [
        (
            "These scores play the real riders in 15-minute slices, the spec's main version: "
            "in each slice, returns and pick-ups cancel before anyone is turned away. A station "
            "that empties and refills inside 15 minutes still looks fine, so every rung's "
            "riders turned away are a floor. The `hourly_` estimates use hourly netting "
            "instead (they cancel over the whole hour) and show how much the step size moves "
            "the totals."
        ),
        "",
        "Riders turned away over the 3 hours after each clock, replaying the real riders.",
        f"Hidden riders (minutes a station sat empty or full) are estimated by `{main}` unless said.",
        "A difference below 0 means fewer riders turned away than code.",
        "",
    ]
    for period in PERIODS:
        if period not in summary:
            continue
        part = summary[period]
        fill = part["fills"][main]
        lines += [
            f"## {period}: {part['decisions']} decisions, {part['clocks']} clocks, {part['days']} days",
            "",
            f"Kinds: {part['kinds']}. Not scored: {part['not_scored'] or 'none'}.",
            "",
            "### Same stations, whose move is better",
            "",
            (
                f"Real vans: {fill['real_vans']['with_a_van']} of "
                f"{fill['real_vans']['station_hours']} station-hours had a real van move in "
                "their 3-hour window. Only there do the day as it happened (real vans kept in) "
                "and no move (no vans) differ."
            ),
            "",
            (
                "Every rung on the same station-hours: the stations the agent ran for at each "
                "clock. Only the move differs. Rung 1 (averages) is code's own steps on the "
                "usual flows; no trouble expected within 3 hours means no move. The day as it "
                "happened (real vans kept in) is the starting point, no move (no vans) a second "
                "reference, and hindsight the ceiling: share of hindsight is riders saved against "
                "the day as it happened, over hindsight's."
            ),
            "",
            (
                "| Rung | Turned away | No bike | No dock | Saved vs the day as it happened "
                "| Saved vs no move | Share of hindsight |"
            ),
            "|---|---|---|---|---|---|---|",
        ]
        for rung, row in fill["rungs"].items():
            lines.append(
                f"| {rung} | {_number(row['turned_away'])} | {_number(row['no_bike'])} "
                f"| {_number(row['no_dock'])} | {_number(row['saved_vs_real_day'])} "
                f"| {_number(row['riders_saved'])} "
                f"| {_percent(row['share_of_ceiling'])} |"
            )
        lines += [
            "",
            (
                "Each step up the ladder, decision by decision (below 0: the higher rung turned "
                "away fewer):"
            ),
            "",
            (
                "| Step | Decisions | Days | Mean | Better / worse / same | 95% range "
                "| Sign-flip p | Days better / worse / same |"
            ),
            "|---|---|---|---|---|---|---|---|",
        ]
        for name, row in fill["steps"].items():
            lines.append(
                _paired_line(name, row)
                + f" {row['days_better']} / {row['days_worse']} / {row['days_same']} |"
            )
        lines += _split_lines(fill["steps_by"]["code_minus_averages"])
        lines += [
            "",
            "### Whole approach, picking included",
            "",
            *_every_lines(fill["all_stations"]),
            "Agent minus code, per decision:",
            "",
            "| Group | Decisions | Days | Mean | Better / worse / same | 95% range | Sign-flip p |",
            "|---|---|---|---|---|---|---|",
        ]
        for group, row in fill["agent_minus_code"].items():
            if row["decisions"]:
                lines.append(_paired_line(group, row))
        lines += [
            "",
            "How much the totals lean on the hidden-rider estimate and the step:",
            "",
            "| Estimate | No move | Averages | Code | Agent | Hindsight | Agent minus code |",
            "|---|---|---|---|---|---|---|",
        ]
        for name, other in part["fills"].items():
            rows = other["rungs"]
            lines.append(
                f"| {name} | {_number(rows['no_move']['turned_away'])} "
                f"| {_number(rows['averages']['turned_away'])} "
                f"| {_number(rows['code']['turned_away'])} | {_number(rows['agent']['turned_away'])} "
                f"| {_number(rows['hindsight']['turned_away'])} "
                f"| {_number(rows['agent']['turned_away'] - rows['code']['turned_away'])} |"
            )
        lines += [
            "",
            "Does the order of the rungs hold under each estimate? Per decision: how many keep the",
            "sign of each difference they have under the main estimate.",
            "",
            (
                "| Estimate | Order in total | Same order | Agent vs code | Code vs averages "
                "| Code vs no move | Agent vs no move |"
            ),
            "|---|---|---|---|---|---|---|",
        ]
        for name, row in part["order"].items():
            pairs = row["pairs"]
            lines.append(
                f"| {name} | {row['total_order']} | {'yes' if row['same_total_order'] else 'no'} "
                + "".join(
                    f"| {pairs[pair]['same_sign']} same, {pairs[pair]['other_sign']} other "
                    for pair in _PAIRS
                )
                + "|"
            )
        lines += ["", "Deadlines (real trouble caught in time; flags and what came after):", ""]
        lines += [
            "| Rung | Trouble | Caught in time | Flags | Saw trouble | A van helped | False |",
            "|---|---|---|---|---|---|---|",
        ]
        for rung, row in part["deadline"].items():
            lines.append(
                f"| {rung} | {row.get('trouble', 0)} | {row.get('caught_in_time', 0)} "
                f"| {row.get('flags', 0)} | {row.get('flags_saw_trouble', 0)} "
                f"| {row.get('flags_truck', 0)} | {row.get('flags_false', 0)} |"
            )
        day = fill["whole_day"]
        lines += [
            "",
            (
                f"Whole day ({day['station_days']} station-days; moves only at the clocks this "
                "label holds, so the day's other hours have no advice from any rung and count "
                "the same for all): "
                f"no move {_number(day['no_move'])}, code {_number(day['code'])}, "
                f"agent {_number(day['agent'])}, averages {_number(day['averages'])}."
            ),
            "",
            (
                f"Changes whose reason cites a tool call: {part['changes_citing_a_tool']['citing']} "
                f"of {part['changes_citing_a_tool']['changes']}."
            ),
            "",
        ]
    lines += _decision_table(decisions, main)
    return "\n".join(lines) + "\n"


def _split_lines(split: dict[str, dict[str, dict[str, Any]]]) -> list[str]:
    """Code minus averages by Paris hour and by station, one small table each."""
    lines: list[str] = []
    for key, title in (("paris_hour", "Paris hour"), ("station_id", "Station")):
        lines += [
            "",
            f"Code minus averages by {title.lower()}:",
            "",
            f"| {title} | Decisions | Mean | Better / worse / same |",
            "|---|---|---|---|",
        ]
        for group, row in split[key].items():
            lines.append(
                f"| {group} | {row['decisions']} | {row['mean']:.2f} "
                f"| {row['better']} / {row['worse']} / {row['same']} |"
            )
    return lines


def _paired_line(name: str, row: dict[str, Any]) -> str:
    """One table row of paired differences, with their day-clustered range and p."""
    spread = "-" if row["low"] is None else f"{row['low']:.2f} to {row['high']:.2f}"
    return (
        f"| {name} | {row['decisions']} | {row['days']} | {row['mean']:.2f} "
        f"| {row['better']} / {row['worse']} / {row['same']} | {spread} "
        f"| {_number(row['p_value'], 3)} |"
    )


def _every_lines(every: dict[str, Any]) -> list[str]:
    """The headline: every rung on every station at every clock, in total, per day and against code."""
    lines = [
        (
            f"Every rung on all stations at every clock ({every['scored']} of "
            f"{every['station_hours']} station-hours scored; not scored: "
            f"{every['not_scored'] or 'none'}). Each rung picks its own stations (averages "
            "from its own list); a station a rung didn't pick gets no move from it, so all "
            "rungs are scored on the same station-hours."
        ),
        "",
        "| Rung | Turned away | Saved vs no move | Minus code, per station-hour | 95% range | Days |",
        "|---|---|---|---|---|---|",
    ]
    for rung, row in every["rungs"].items():
        versus = every["versus_code"].get(rung)
        spread = (
            "-"
            if versus is None or versus["low"] is None
            else f"{versus['low']:.2f} to {versus['high']:.2f}"
        )
        lines.append(
            f"| {rung} | {_number(row['turned_away'])} | {_number(row['riders_saved'])} "
            f"| {'-' if versus is None else f'{versus["mean"]:.2f}'} | {spread} "
            f"| {'-' if versus is None else versus['days']} |"
        )
    lines += ["", "Per day:", "", "| Day | " + " | ".join(EVERY_RUNG) + " |"]
    lines.append("|---" * (len(EVERY_RUNG) + 1) + "|")
    for day in every["per_day"]:
        lines.append(
            f"| {day['paris_date']} | "
            + " | ".join(_number(day[rung]) for rung in EVERY_RUNG)
            + " |"
        )
    return [*lines, ""]


def _decision_table(decisions: Sequence[Row], fill: str) -> list[str]:
    """Every decision's riders turned away, when there are few enough to list."""
    decided = _by_decision(decisions, fill)
    if not decided or len(decided) > LIST_ALL_UP_TO:
        return []
    lines = [
        "## Each decision",
        "",
        (
            "| Clock | Station | Decision | Averages | Code | Agent | No move | Averages | Code "
            "| Agent | Hindsight (move) |"
        ),
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for (clock, station_id), rungs in sorted(decided.items()):
        agent = rungs["agent"]
        lines.append(
            f"| {clock[:16]} | {station_id} | {agent['decision']} | {agent['averages_move']} "
            f"| {agent['code_move']} | {agent['agent_move']} "
            f"| {_number(rungs['no_move']['turned_away'])} "
            f"| {_number(rungs['averages']['turned_away'])} "
            f"| {_number(rungs['code']['turned_away'])} | {_number(agent['turned_away'])} "
            f"| {_number(rungs['hindsight']['turned_away'])} ({rungs['hindsight']['move']}) |"
        )
    return [*lines, ""]
