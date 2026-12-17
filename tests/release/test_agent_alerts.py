"""infra/agent_alerts.tf must match what the agent job really logs: a renamed event or a changed station would leave an alert that never fires."""

import pathlib
import re
from typing import Any

import yaml

from velib.agent import tables
from velib.agent.job.setup import settings

REPO = pathlib.Path(__file__).resolve().parents[2]
ALERTS = REPO / "infra/agent_alerts.tf"


def _list(name: str) -> list[str]:
    """The quoted or bare items of the Terraform list `name`."""
    found = re.search(rf"^  {name}\s*=\s*\[(.*?)\]", ALERTS.read_text(), re.MULTILINE | re.DOTALL)
    assert found, f"{name} is not in {ALERTS.name}"
    return re.findall(r"^\s*\"?(\w+)\"?,", found[1], re.MULTILINE)


def test_the_failed_run_alert_watches_exactly_the_ten_stations_the_job_runs_on() -> None:
    assert [int(station) for station in _list("agent_stations")] == settings.development_stations()


def _job_code() -> str:
    """The agent job's code and its score write's, wherever the evals package sits."""
    return "".join(
        path.read_text()
        for path in (REPO / "src/velib").rglob("*.py")
        if path.name in {"run_hour.py", "job_then_scores.py"}
    )


def test_the_failure_alert_waits_for_every_way_an_hour_is_lost_and_the_code_logs_each() -> None:
    events = _list("agent_failure_events")
    code = _job_code()
    assert set(events) == {
        "agent_hour_missed",
        "agent_hours_never_ran",
        "station_not_saved",
        "eval_scores_failed",
        "eval_scores_timed_out",
    }
    assert [event for event in events if f'"{event}"' not in code] == []


def test_the_failed_run_alert_reads_the_line_and_field_the_job_ends_an_hour_with() -> None:
    alerts = ALERTS.read_text()
    event = re.search(r'jsonPayload\.event=\\"(\w+)\\" AND', alerts)
    field = re.search(r'jsonPayload\.(\w+)\.\\"\$\{station\}\\"=\\"(\w+)\\"', alerts)
    assert event
    assert field
    assert field[2] == tables.DecisionSource.FAILED.value
    logged = re.search(rf'logger\.info\(\s*"{event[1]}",(.*?)\n    \)', _job_code(), re.DOTALL)
    assert logged, f"the job logs no {event[1]} line"
    assert f"{field[1]}=" in logged[1]


def _manifest(name: str) -> dict[str, Any]:
    """A CronJob of deploy/agent-job/."""
    return yaml.safe_load((REPO / "deploy/agent-job" / name).read_text())


def test_the_alerts_look_at_the_live_jobs_own_pods_and_names_and_not_at_development_runs() -> None:
    alerts = ALERTS.read_text()
    cronjob, final = _manifest("cronjob.yaml"), _manifest("final-scores.yaml")
    pod = cronjob["spec"]["jobTemplate"]["spec"]["template"]
    container = re.search(r'resource\.labels\.container_name=\\"([\w-]+)\\"', alerts)
    label = re.search(r'app_kubernetes_io/name\\"=\\"([\w-]+)\\"', alerts)
    names = re.search(r'involvedObject\.name=~\\"(.+?)\\"', alerts)
    assert container
    assert label
    assert names
    assert container[1] == pod["spec"]["containers"][0]["name"]
    assert label[1] == pod["metadata"]["labels"]["app.kubernetes.io/name"]
    for name in (cronjob["metadata"]["name"], final["metadata"]["name"]):
        assert re.search(names[1], name)
        assert re.search(names[1], f"{name}-29958128")
    assert not re.search(names[1], "dev-agent-2026-12-10-045936")


def test_a_job_started_by_hand_from_the_cronjob_sends_no_email() -> None:
    """Kubernetes logs a Warning, UnexpectedJob, for `kubectl create job --from=cronjob/...`."""
    warnings = re.search(
        r'"jsonPayload\.type=\\"Warning\\"",(.*?)\]\)', ALERTS.read_text(), re.DOTALL
    )
    assert warnings
    assert re.findall(r'"(.+)",', warnings[1]) == [r"NOT jsonPayload.reason=\"UnexpectedJob\""]
