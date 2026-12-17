"""infra/agent_alerts.tf must match what the agent job really logs: a renamed event or a changed station would leave an alert that never fires."""

import pathlib
import re

from velib.agent.job import settings

REPO = pathlib.Path(__file__).resolve().parents[1]
ALERTS = REPO / "infra/agent_alerts.tf"


def _list(name: str) -> list[str]:
    """The quoted or bare items of the Terraform list `name`."""
    found = re.search(rf"^  {name}\s*=\s*\[(.*?)\]", ALERTS.read_text(), re.MULTILINE | re.DOTALL)
    assert found, f"{name} is not in {ALERTS.name}"
    return re.findall(r"^\s*\"?(\w+)\"?,", found[1], re.MULTILINE)


def test_the_fallback_alert_watches_exactly_the_ten_stations_the_job_runs_on() -> None:
    assert [int(station) for station in _list("agent_stations")] == settings.development_stations()


def test_every_event_the_failure_alert_waits_for_is_one_the_code_logs() -> None:
    events = _list("agent_failure_events")
    code = "".join(
        path.read_text()
        for path in (REPO / "src/velib").rglob("*.py")
        if path.name in {"run.py", "job_then_scores.py"}
    )
    assert events
    assert [event for event in events if f'"{event}"' not in code] == []
