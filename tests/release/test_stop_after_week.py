"""The take-home week's end: the forecast's last run, and the job that stops the collectors."""

import datetime
import os
import pathlib
import shutil
import subprocess
import zoneinfo
from typing import Any

import pytest
import yaml

REPO = pathlib.Path(__file__).resolve().parents[2]
NOW = datetime.datetime(2026, 12, 16, 12, 0, tzinfo=datetime.UTC)
YEAR_END = datetime.datetime(2027, 1, 1, tzinfo=datetime.UTC)


def rendered(folder: str) -> list[dict[str, Any]]:
    """The objects `kubectl kustomize` makes from a folder, as the deploy scripts apply them."""
    result = subprocess.run(
        ["kubectl", "kustomize", str(REPO / folder)],  # noqa: S607 - kubectl's place differs by machine
        capture_output=True,
        text=True,
        check=True,
    )
    return list(yaml.safe_load_all(result.stdout))


def one(objects: list[dict[str, Any]], kind: str, name: str) -> dict[str, Any]:
    """The one object of this kind and name."""
    [found] = [o for o in objects if o["kind"] == kind and o["metadata"]["name"] == name]
    return found


def starts(cronjob: dict[str, Any]) -> list[datetime.datetime]:
    """Every start (UTC) from NOW to the year's end, for schedules made of `*`, `n` and `n-m`."""
    zone = zoneinfo.ZoneInfo(cronjob["spec"]["timeZone"])
    fields = cronjob["spec"]["schedule"].split()
    assert fields[4] == "*"

    def fits(field: str, value: int) -> bool:
        low, _, high = field.partition("-")
        return field == "*" or int(low) <= value <= int(high or low)

    found = []
    moment = NOW
    while moment < YEAR_END:
        local = moment.astimezone(zone)
        parts = (local.minute, local.hour, local.day, local.month)
        if all(fits(f, v) for f, v in zip(fields, parts, strict=False)):
            found.append(moment)
        moment += datetime.timedelta(minutes=1)
    return found


def test_the_forecast_runs_every_hour_until_23_08_paris_on_friday_then_never() -> None:
    cronjob = one(rendered("deploy/forecast-hourly"), "CronJob", "forecast-hourly")

    last = datetime.datetime(2026, 12, 18, 22, 8, tzinfo=datetime.UTC)
    first = datetime.datetime(2026, 12, 16, 12, 8, tzinfo=datetime.UTC)
    hours = int((last - first) / datetime.timedelta(hours=1))
    assert starts(cronjob) == [first + datetime.timedelta(hours=h) for h in range(hours + 1)]


def test_the_collectors_are_stopped_at_01_15_paris_on_saturday_with_five_more_tries() -> None:
    cronjob = one(rendered("deploy/base"), "CronJob", "collector-stop")

    first = datetime.datetime(2026, 12, 19, 0, 15, tzinfo=datetime.UTC)
    assert starts(cronjob) == [first + datetime.timedelta(hours=h) for h in range(6)]
    [container] = cronjob["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"]
    assert container["args"] == [
        "--namespace=velib",
        "scale",
        "deployment/collector",
        "--replicas=0",
    ]


def test_the_stopper_may_only_read_and_scale_the_one_deployment() -> None:
    objects = rendered("deploy/base")
    pod = one(objects, "CronJob", "collector-stop")["spec"]["jobTemplate"]["spec"]["template"]
    account = pod["spec"]["serviceAccountName"]

    granted = [
        o["roleRef"]
        for o in objects
        if o["kind"] in ("RoleBinding", "ClusterRoleBinding")
        and any(s["name"] == account for s in o["subjects"])
    ]
    assert account == "collector-stop"
    assert [(ref["kind"], ref["name"]) for ref in granted] == [("Role", "collector-stop")]
    assert one(objects, "Role", "collector-stop")["rules"] == [
        {
            "apiGroups": ["apps"],
            "resources": ["deployments"],
            "resourceNames": ["collector"],
            "verbs": ["get"],
        },
        {
            "apiGroups": ["apps"],
            "resources": ["deployments/scale"],
            "resourceNames": ["collector"],
            "verbs": ["patch"],
        },
    ]


def test_the_collector_file_sets_no_copy_count_so_an_apply_cannot_restart_it() -> None:
    assert "replicas" not in one(rendered("deploy/base"), "Deployment", "collector")["spec"]


FAKES = {
    "git": 'case "$1" in status) ;; rev-parse) echo abc1234 ;; esac',
    "terraform": "echo value",
    "gcloud": "echo /nowhere",
    "docker": (
        'while (($#)); do if [[ "$1" == --metadata-file ]]; then'
        """ echo '{"containerimage.digest":"sha256:1"}' >"$2"; fi; shift; done"""
    ),
    "kubeconform": "cat >/dev/null",
    "kubectl": """echo "$*" >>"$FAKE_LOG"
case " $* " in
  *" current-context "*) echo the-context ;;
  *" get namespace "*) echo namespace/velib ;;
  *" get deployment collector "*) printf '%s' "$FAKE_DEPLOYMENT" ;;
  *" get job "*) echo "Complete " ;;
esac""",
}


@pytest.mark.parametrize(
    ("existing", "scaled"),
    [("", True), ("deployment.apps/collector", False)],
    ids=["first-release", "later-release"],
)
def test_a_release_sets_two_copies_only_the_first_time(
    tmp_path: pathlib.Path, existing: str, scaled: bool
) -> None:
    (tmp_path / "scripts/release").mkdir(parents=True)
    shutil.copy(REPO / "scripts/release/deploy.sh", tmp_path / "scripts/release")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in FAKES.items():
        (bin_dir / name).write_text(f"#!/usr/bin/env bash\n{body}\n")
        (bin_dir / name).chmod(0o755)

    result = subprocess.run(
        ["/bin/bash", str(tmp_path / "scripts/release/deploy.sh")],
        capture_output=True,
        text=True,
        check=False,
        env={
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "FAKE_LOG": str(tmp_path / "calls.log"),
            "FAKE_DEPLOYMENT": existing,
        },
    )

    assert result.returncode == 0, result.stderr
    calls = (tmp_path / "calls.log").read_text().splitlines()
    scale = "--context the-context -n velib scale deployment/collector --replicas=2"
    assert (scale in calls) is scaled
    if scaled:
        applied = next(
            i for i, c in enumerate(calls) if " apply " in c and "step=run" in c and "dry" not in c
        )
        assert calls.index(scale) > applied
