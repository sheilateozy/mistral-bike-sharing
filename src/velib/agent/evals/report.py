"""Add up the scored rows into a summary, and write it as CSV, JSON and a short Markdown report."""

import collections
import csv
import dataclasses
import datetime
import json
import math
import pathlib
import statistics
from collections.abc import Callable, Iterable, Sequence
from typing import Any, Final

from velib.agent.evals import stats

type Row = dict[str, Any]

PERIODS: Final = ("dev", "held_out", "after")
RUNGS: Final = ("no_move", "code", "agent", "hindsight")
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


def write_files(
    out_dir: pathlib.Path,
    summary: dict[str, Any],
    decisions: Sequence[Row],
    averages: Sequence[Row],
    days: Sequence[Row],
) -> None:
    """Write the four tables and the report into `out_dir`, making it if needed."""
    out_dir.mkdir(parents=True, exist_ok=True)
    write_csv(out_dir / "decisions.csv", decisions)
    write_csv(out_dir / "averages.csv", averages)
    write_csv(out_dir / "whole_day.csv", days)
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2, default=str) + "\n")
    (out_dir / "report.md").write_text(markdown(summary, decisions))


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


def _fill_summary(
    decisions: Sequence[Row], averages: Sequence[Row], days: Sequence[Row], fill: str
) -> dict[str, Any]:
    """Everything one estimate of hidden riders says, for one period."""
    decided = _by_decision(decisions, fill)
    ceiling = sum(rungs["hindsight"]["riders_saved"] for rungs in decided.values())
    rung_summary = {}
    for rung in RUNGS:
        rows = [rungs[rung] for rungs in decided.values()]
        saved = sum(row["riders_saved"] for row in rows)
        rung_summary[rung] = {
            "decisions": len(rows),
            "turned_away": round(sum(row["turned_away"] for row in rows), 6),
            "no_bike": round(sum(row["no_bike"] for row in rows), 6),
            "no_dock": round(sum(row["no_dock"] for row in rows), 6),
            "riders_saved": round(saved, 6),
            "saved_per_decision": round(saved / len(rows), 6) if rows else None,
            "share_of_ceiling": _share(saved, ceiling),
        }
    clocks = {clock for clock, _ in decided}
    listed = [row for row in averages if row["fill"] == fill]
    scored = [row for row in listed if row["scored"]]
    clock_ceiling = sum(
        rungs["hindsight"]["riders_saved"]
        for (clock, _), rungs in decided.items()
        if clock in clocks
    )
    averages_saved = sum(row["riders_saved"] for row in scored if row["clock"] in clocks)
    differences = {}
    for group, keep in _GROUPS.items():
        by_day: dict[datetime.date, list[float]] = collections.defaultdict(list)
        for rungs in decided.values():
            if keep(rungs["agent"]):
                by_day[datetime.date.fromisoformat(rungs["agent"]["paris_date"])].append(
                    rungs["agent"]["turned_away"] - rungs["code"]["turned_away"]
                )
        differences[group] = dataclasses.asdict(stats.paired(by_day))
    whole = [row for row in days if row["fill"] == fill and row["scored"]]
    return {
        "rungs": rung_summary,
        "averages": {
            "listed": len(listed),
            "scored": len(scored),
            "no_move": round(sum(row["no_move"] for row in scored), 6),
            "turned_away": round(sum(row["turned_away"] for row in scored), 6),
            "riders_saved": round(averages_saved, 6),
            "share_of_ceiling": _share(averages_saved, clock_ceiling),
        },
        "agent_minus_code": differences,
        "whole_day": {
            "station_days": len(whole),
            **{
                rung: round(sum(row[rung] for row in whole), 6)
                for rung in ("no_move", "code", "agent", "averages")
            },
        },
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


def summarise(
    label: str,
    decisions: Sequence[Row],
    averages: Sequence[Row],
    days: Sequence[Row],
    deadlines: Sequence[Row],
    fills: Sequence[str],
) -> dict[str, Any]:
    """The summary of one label, per period (development days, held-out week, later)."""
    summary: dict[str, Any] = {"label": label, "main_fill": fills[0]}
    for period in PERIODS:
        in_period = [row for row in decisions if row["period"] == period]
        if not in_period:
            continue
        one = {(row["clock"], row["station_id"]): row for row in in_period}
        deadline: dict[str, dict[str, int]] = {}
        for row in deadlines:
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
                    [row for row in averages if row["period"] == period],
                    [row for row in days if row["period"] == period],
                    fill,
                )
                for fill in fills
            },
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
        "Riders turned away over the 3 hours after each decision, replaying the real riders.",
        f"Hidden riders (minutes a station sat empty or full) are estimated by `{main}` unless said.",
        "Agent minus code below 0 means the agent turned away fewer riders.",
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
            "| Rung | Turned away | No bike | No dock | Saved vs no move | Share of hindsight |",
            "|---|---|---|---|---|---|",
        ]
        for rung, row in fill["rungs"].items():
            lines.append(
                f"| {rung} | {_number(row['turned_away'])} | {_number(row['no_bike'])} "
                f"| {_number(row['no_dock'])} | {_number(row['riders_saved'])} "
                f"| {_percent(row['share_of_ceiling'])} |"
            )
        averages = fill["averages"]
        lines += [
            (
                f"| averages (own list, {averages['scored']} scored) "
                f"| {_number(averages['turned_away'])} | | "
                f"| {_number(averages['riders_saved'])} | {_percent(averages['share_of_ceiling'])} |"
            ),
            "",
            "Agent minus code, per decision:",
            "",
            "| Group | Decisions | Days | Mean | Better / worse / same | 95% range | Sign-flip p |",
            "|---|---|---|---|---|---|---|",
        ]
        for group, row in fill["agent_minus_code"].items():
            if not row["decisions"]:
                continue
            spread = "-" if row["low"] is None else f"{row['low']:.2f} to {row['high']:.2f}"
            lines.append(
                f"| {group} | {row['decisions']} | {row['days']} | {row['mean']:.2f} "
                f"| {row['better']} / {row['worse']} / {row['same']} | {spread} "
                f"| {_number(row['p_value'], 3)} |"
            )
        lines += [
            "",
            "How much the totals lean on the hidden-rider estimate:",
            "",
            "| Estimate | No move | Code | Agent | Hindsight | Agent minus code |",
            "|---|---|---|---|---|---|",
        ]
        for name, other in part["fills"].items():
            rows = other["rungs"]
            lines.append(
                f"| {name} | {_number(rows['no_move']['turned_away'])} "
                f"| {_number(rows['code']['turned_away'])} | {_number(rows['agent']['turned_away'])} "
                f"| {_number(rows['hindsight']['turned_away'])} "
                f"| {_number(rows['agent']['turned_away'] - rows['code']['turned_away'])} |"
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
                f"Whole day ({day['station_days']} station-days, only the clocks this label holds): "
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


def _decision_table(decisions: Sequence[Row], fill: str) -> list[str]:
    """Every decision's riders turned away, when there are few enough to list."""
    decided = _by_decision(decisions, fill)
    if not decided or len(decided) > LIST_ALL_UP_TO:
        return []
    lines = [
        "## Each decision",
        "",
        "| Clock | Station | Decision | Code | Agent | No move | Code | Agent | Hindsight (move) |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for (clock, station_id), rungs in sorted(decided.items()):
        agent = rungs["agent"]
        lines.append(
            f"| {clock[:16]} | {station_id} | {agent['decision']} | {agent['code_move']} "
            f"| {agent['agent_move']} | {_number(rungs['no_move']['turned_away'])} "
            f"| {_number(rungs['code']['turned_away'])} | {_number(agent['turned_away'])} "
            f"| {_number(rungs['hindsight']['turned_away'])} ({rungs['hindsight']['move']}) |"
        )
    return [*lines, ""]
