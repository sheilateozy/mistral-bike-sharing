"""The station run's instructions: the owner's text, then times, where columns are, the tables.

The owner's text is `instructions.md`, kept word for word. Its blocks between
`<!-- anomaly -->` and `<!-- /anomaly -->`, and its table rows marked "(anomaly)",
go in only for a run where an anomaly fired at its station; the markers never do.
Nothing here says whether the run is live or a replay, or that the data stops at a
point in time: the run is told the time now, and nothing more.
"""

import functools
import importlib.resources
import re
from typing import Final

from velib.agent.review.station.facts import StationFacts

# Saved with every run. Change it whenever the text below, `instructions.md` or the
# station map changes, so runs made under different instructions can be told apart.
PROMPT_VERSION: Final = "station-2026-12-16.21"

# An anomaly-only block, with the blank line after it.
_ANOMALY_BLOCK: Final = re.compile(r"<!-- anomaly -->\n.*?<!-- /anomaly -->\n(?:\n)?", re.DOTALL)
_ANOMALY_MARKER: Final = re.compile(r"<!-- /?anomaly -->\n")
_ANOMALY_ROW: Final = re.compile(r"^\|[^\n]*? \(anomaly\) \|[^\n]*\n", re.MULTILINE)
_ROW_MARK: Final = " (anomaly) |"

# What follows the owner's text: how times are written, and where columns are.
_REST: Final = """\
# Times

All times in the data are UTC, and a row is named by its end. An hourly row whose ts is 14:00 \
UTC is the hour from 13:00 to 14:00 UTC, and a 15-minute row whose ts is 14:00 UTC is the 15 \
minutes from 13:45 to 14:00 UTC. Your brief gives Paris times, and a Paris clock time such as \
14:00 there names the START of an hour.

# Which table has what

The columns most often looked for in the wrong place:

- `station_hourly`: the raw hour. `pickups`, `returns`, `truck_in`, `truck_out`, \
`readings_got`, `readings_empty`, `readings_full`, `bikes`, `docks`, the station's flags. It \
has the counted trips only; the model's numbers (`pickups_model`, `returns_model`) are on \
`station_hourly_model`.
- `station_hourly_model`: `pickups_model`, `returns_model`, `minutes_with_bike`, \
`minutes_with_dock`, the network's totals, the neighbours' totals, named \
`neighbour_readings_got`, `neighbour_readings_empty`, `neighbour_readings_full` (with \
`neighbours` and `neighbours_out_of_service`), and the Paris calendar. No `truck_in`, no \
`readings_got`.
- `calendar_hourly`: `paris_date`, `paris_hour`, `weekday`, `day_type`. `station_hourly` has \
no Paris time.
- `station_neighbours_hourly`: the same neighbour counts as `station_hourly_model`, for the \
stations within 300 metres, but named `readings_got`, `readings_empty`, `readings_full` (with \
`neighbours` and `neighbours_out_of_service`). Prefer `station_hourly_model`; you never need both.
- `flows_15min`: `pickups`, `returns`, `truck_in`, `truck_out` per 15 minutes. No bike count: \
that is in `station_status_15min`.

When you join, put the table's alias in front of every column, and join with USING, so `ts` \
and `station_id` aren't ambiguous. One station's last 6 hours, with the calendar and the \
neighbours:

```sql
SELECT c.paris_date, c.paris_hour, h.pickups, m.pickups_model, h.returns, m.returns_model,
       h.truck_in, h.truck_out, h.bikes, h.docks, h.readings_empty, h.readings_full,
       m.neighbours, m.neighbour_readings_empty, m.neighbour_readings_full
FROM station_hourly h
JOIN station_hourly_model m USING (station_id, ts)
JOIN calendar_hourly c USING (ts)
WHERE h.station_id = 213688169 AND h.ts > now() - interval '6 hours'
ORDER BY h.ts
```

# The tables you can query

"""


@functools.cache
def _package_texts() -> tuple[str, str, str]:
    """The owner's instructions, the hourly data's table map and the job's own, read once."""
    velib = importlib.resources.files("velib")
    station = velib / "agent" / "review" / "station"
    return (
        (station / "instructions.md").read_text(encoding="utf-8"),
        (velib / "table_map.md").read_text(encoding="utf-8"),
        (station / "table_map_station.md").read_text(encoding="utf-8"),
    )


def _table_maps() -> tuple[str, str]:
    """The hourly data's table map and the job's own."""
    _, hourly, station = _package_texts()
    return hourly, station


def instructions(anomaly_fired: bool) -> str:
    """The owner's text for one run: the anomaly parts kept or left out, never their markers."""
    text, _, _ = _package_texts()
    if anomaly_fired:
        return _ANOMALY_MARKER.sub("", text).replace(_ROW_MARK, " |")
    return _ANOMALY_ROW.sub("", _ANOMALY_BLOCK.sub("", text))


def system_prompt(facts: StationFacts) -> str:
    """The whole prompt for one run: the instructions, then both table maps as they are."""
    hourly, station = _table_maps()
    return "".join((instructions(facts.anomaly_fired), "\n", _REST, hourly, "\n", station))
