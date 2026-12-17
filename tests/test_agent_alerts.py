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


def _job_code() -> str:
    """The agent job's code and its score write's, wherever the evals package sits."""
    return "".join(
        path.read_text()
        for path in (REPO / "src/velib").rglob("*.py")
        if path.name in {"run.py", "job_then_scores.py"}
    )


def test_every_event_the_failure_alert_waits_for_is_one_the_code_logs() -> None:
    events = _list("agent_failure_events")
    code = _job_code()
    assert events
    assert [event for event in events if f'"{event}"' not in code] == []


def test_the_fallback_alert_reads_the_line_and_field_the_job_ends_an_hour_with() -> None:
    alerts = ALERTS.read_text()
    event = re.search(r'jsonPayload\.event=\\"(\w+)\\" AND', alerts)
    field = re.search(r'jsonPayload\.(\w+)\.\\"\$\{station\}', alerts)
    assert event
    assert field
    logged = re.search(rf'logger\.info\(\s*"{event[1]}",(.*?)\n    \)', _job_code(), re.DOTALL)
    assert logged, f"the job logs no {event[1]} line"
    assert f"{field[1]}=" in logged[1]
