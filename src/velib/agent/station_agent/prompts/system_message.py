"""The station run's instructions and its `query_data` text: the two prompt files, as they are.

`instructions.md` is the whole system prompt. Its blocks between `<!-- anomaly -->`
and `<!-- /anomaly -->`, and its table rows marked "(anomaly)", go in only for a run
where an anomaly fired at its station; the markers never do. `query_data_tool.md` is
the whole description of `query_data`: the tables and columns the run may use, and
no others. Nothing here says whether the run is live or a replay, or that the data
stops at a point in time: the run is told the time now, and nothing more.
"""

import importlib.resources
import re
from typing import Final

from velib.agent.station_agent.facts import StationFacts
from velib.agent.station_agent.tools import tool_definitions as tools

# Saved with every run. Change it whenever `instructions.md`, `query_data_tool.md` or
# this code changes, so runs made under different instructions can be told apart.
PROMPT_VERSION: Final = "station-2026-12-17.29"

# An anomaly-only block, with the blank line after it.
_ANOMALY_BLOCK: Final = re.compile(r"<!-- anomaly -->\n.*?<!-- /anomaly -->\n(?:\n)?", re.DOTALL)
_ANOMALY_MARKER: Final = re.compile(r"<!-- /?anomaly -->\n")
_ANOMALY_ROW: Final = re.compile(r"^\|[^\n]*? \(anomaly\) \|[^\n]*\n", re.MULTILINE)
_ROW_MARK: Final = " (anomaly) |"


def _package_text(name: str) -> str:
    """One of the prompt files, as it is in the package."""
    return (importlib.resources.files("velib.agent.station_agent.prompts") / name).read_text(
        encoding="utf-8"
    )


_INSTRUCTIONS: Final = _package_text("instructions.md")

# The station run's look-up tools: `query_data` told only the tables it may use.
LOOKUP_TOOLS: Final = (
    tools.query_data_tool(_package_text("query_data_tool.md").strip()),
    tools.WEB_SEARCH_TOOL,
)


def instructions(anomaly_fired: bool) -> str:
    """The instructions for one run: the anomaly parts kept or left out, never their markers."""
    if anomaly_fired:
        return _ANOMALY_MARKER.sub("", _INSTRUCTIONS).replace(_ROW_MARK, " |")
    return _ANOMALY_ROW.sub("", _ANOMALY_BLOCK.sub("", _INSTRUCTIONS))


def system_prompt(facts: StationFacts) -> str:
    """The whole prompt for one run: its instructions."""
    return instructions(facts.anomaly_fired)
