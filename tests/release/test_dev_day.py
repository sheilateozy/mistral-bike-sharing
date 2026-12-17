"""scripts/runs/dev_day.sh: a past day runs in a copy of the live CronJobs' own pods, started by hand."""

import json
import os
import pathlib
import subprocess
from typing import Any

import pytest
import yaml

REPO = pathlib.Path(__file__).resolve().parents[2]
CRONJOBS = {
    "forecast-hourly": REPO / "deploy/forecast-hourly/cronjob.yaml",
    "agent-job": REPO / "deploy/agent-job/cronjob.yaml",
}


def live(name: str) -> dict[str, Any]:
    """The live CronJob, as the repo has it."""
    return yaml.safe_load(CRONJOBS[name].read_text())


ALL_SAVED = "checked 28 hours"


def start(
    tmp_path: pathlib.Path,
    *args: str,
    minute: int = 20,
    paused: bool = True,
    checks: tuple[str, ...] = (ALL_SAVED,),
    ended: str = "echo Complete",
) -> tuple[subprocess.CompletedProcess[str], list[dict[str, Any]]]:
    """Run the script against a fake cluster; give its result and the Jobs it created, in order.

    `checks` is what each check for saved forecasts prints, one after the other; `ended` is
    the shell command that answers how a Job ended.
    """
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(parents=True)
    for name in CRONJOBS:
        cronjob = live(name)
        cronjob["spec"]["suspend"] = paused
        (tmp_path / f"{name}.json").write_text(json.dumps(cronjob))
    for turn, said in enumerate(checks):
        (tmp_path / f"check-{turn}").write_text(said + "\n")
    fakes = {
        "gcloud": "echo /nowhere",
        "date": f'case "$*" in *%M) echo {minute:02d} ;; *) echo 102030 ;; esac',
        "kubectl": f"""case " $* " in
  *" current-context "*) echo ctx ;;
  *" get cronjob "*) cat "{tmp_path}/$7.json" ;;
  *" get job "*) {ended} ;;
  *" logs "*)
    said=$(ls "{tmp_path}"/said-* 2>/dev/null | wc -l | tr -d ' ')
    touch "{tmp_path}/said-$said"
    cat "{tmp_path}/check-$said" ;;
  *" create -f - "*)
    made=$(ls "{tmp_path}"/created-* 2>/dev/null | wc -l | tr -d ' ')
    cat >"{tmp_path}/created-$made.json" ;;
esac""",
    }
    for name, body in fakes.items():
        (bin_dir / name).write_text(f"#!/usr/bin/env bash\n{body}\n")
        (bin_dir / name).chmod(0o755)
    result = subprocess.run(
        ["/bin/bash", str(REPO / "scripts/runs/dev_day.sh"), *args],
        capture_output=True,
        text=True,
        check=False,
        env={"PATH": f"{bin_dir}:{os.environ['PATH']}"},
    )
    return result, [
        json.loads(created.read_text()) for created in sorted(tmp_path.glob("created-*.json"))
    ]


def test_the_agent_day_is_the_live_pod_with_the_days_24_hours_then_judges_and_scores(
    tmp_path: pathlib.Path,
) -> None:
    result, jobs = start(tmp_path, "agent", "2026-12-08")

    assert result.returncode == 0, result.stderr
    # Every forecast is there, so none is made: the check, then the day.
    check, job = jobs
    assert check["spec"]["template"]["spec"]["containers"][0]["command"] == [
        *("python", "-m", "velib.forecast.saving.saved"),
        *("--clock", "2026-12-07T19:00Z", "--last-clock", "2026-12-08T22:00Z"),
    ]
    pod = job["spec"]["template"]["spec"]
    live_pod = live("agent-job")["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    command = pod["containers"][0].pop("command")
    del live_pod["containers"][0]["command"]
    # Everything but the command is the live pod's: image, logins, keys, limits, machine.
    assert pod == live_pod
    # One pod, ever: a second would pay for the same agent runs again.
    assert job["spec"]["backoffLimit"] == 0
    assert "podFailurePolicy" not in job["spec"]

    # What the pod's shell really runs, with a `python` that prints its arguments.
    fake = tmp_path / "pod"
    fake.mkdir()
    (fake / "python").write_text('#!/bin/sh\necho "$*"\n')
    (fake / "python").chmod(0o755)
    env = {"PATH": f"{fake}:/bin:/usr/bin"}
    ran = subprocess.run(
        command, capture_output=True, text=True, check=True, env=env
    ).stdout.splitlines()
    label = "dev-day-2026-12-08"
    hours = ["2026-12-07T23:00Z"] + [f"2026-12-08T{hour:02d}:00Z" for hour in range(23)]
    assert ran == [
        *(f"-m velib.agent.job --replay {label} --clock {hour}" for hour in hours),
        # This day's rows only: the live set's are never written again.
        f"-m velib.evals --judge --label {label}",
        f"-m velib.evals --write-scores --label {label}",
    ]

    # A failed hour stops the day: no more paid runs on top of it.
    (fake / "python").write_text('#!/bin/sh\necho "$*"\nexit 1\n')
    broken = subprocess.run(command, capture_output=True, text=True, check=False, env=env)
    assert broken.returncode == 1
    assert len(broken.stdout.splitlines()) == 1


@pytest.mark.parametrize(("minute", "minutes_left"), [(15, 48), (25, 38)])
def test_the_forecasts_are_the_live_pod_for_the_day_and_the_4_hours_before_it(
    tmp_path: pathlib.Path, minute: int, minutes_left: int
) -> None:
    result, jobs = start(tmp_path, "forecasts", "2026-12-08", minute=minute)

    assert result.returncode == 0, result.stderr
    (job,) = jobs
    pod = job["spec"]["template"]["spec"]
    live_pod = live("forecast-hourly")["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    live_pod["containers"][0]["args"] += [
        *("--replay", "dev-day-2026-12-08"),
        *("--clock", "2026-12-07T19:00Z"),
        *("--last-clock", "2026-12-08T22:00Z"),
    ]
    assert pod == live_pod
    # Stopped at 3 past, before the live forecast needs the machine at 8 past.
    assert job["spec"]["activeDeadlineSeconds"] == minutes_left * 60


def test_a_day_that_stopped_part_way_starts_again_at_the_hour_given(
    tmp_path: pathlib.Path,
) -> None:
    _, jobs = start(tmp_path, "agent", "2026-12-08", "22")

    command = jobs[-1]["spec"]["template"]["spec"]["containers"][0]["command"]
    assert command[-3:] == ["2026-12-08T21:00Z", "2026-12-08T22:00Z", "score"]


def test_the_week_runs_its_seven_days_in_order_and_scores_each_as_it_ends(
    tmp_path: pathlib.Path,
) -> None:
    result, jobs = start(tmp_path, "week")

    assert result.returncode == 0, result.stderr
    check, job = jobs
    checked = check["spec"]["template"]["spec"]["containers"][0]["command"]
    assert checked[-3::2] == ["2026-12-04T19:00Z", "2026-12-11T22:00Z"]
    command = job["spec"]["template"]["spec"]["containers"][0]["command"]
    label, *steps = command[4:]
    assert label == "dev-week-2026-12-05"
    assert [at for at, step in enumerate(steps) if step == "score"] == list(range(24, 175, 25))
    hours = [step for step in steps if step != "score"]
    assert hours == sorted(hours)
    assert (hours[0], hours[-1], len(set(hours))) == ("2026-12-04T23:00Z", "2026-12-11T22:00Z", 168)


def test_a_week_that_stopped_goes_on_from_the_day_and_hour_given(tmp_path: pathlib.Path) -> None:
    _, jobs = start(tmp_path, "week", "2026-12-10", "22")

    steps = jobs[-1]["spec"]["template"]["spec"]["containers"][0]["command"][5:]
    assert steps[:4] == ["2026-12-10T21:00Z", "2026-12-10T22:00Z", "score", "2026-12-10T23:00Z"]
    assert (steps[-1], len(steps)) == ("score", 2 + 1 + 24 + 1)


def test_the_week_never_starts_without_every_forecast(tmp_path: pathlib.Path) -> None:
    result, jobs = start(tmp_path, "week", checks=(f"missing 2026-12-08T10:00Z\n{ALL_SAVED}",))

    assert result.returncode != 0
    assert "2026-12-08T10:00Z" in result.stderr
    assert names(jobs) == ["check"]


@pytest.mark.parametrize(
    ("args", "minute", "paused"),
    [
        pytest.param(("agent", "2026-12-12"), 20, True, id="a day of the take-home week"),
        pytest.param(("forecasts", "2026-12-04"), 20, True, id="a day before the dev days"),
        pytest.param(("agent", "2026-12-08", "24"), 20, True, id="no such hour"),
        pytest.param(("forecasts", "2026-12-08"), 14, True, id="while the live forecast runs"),
        pytest.param(("forecasts", "2026-12-08"), 26, True, id="too late to finish"),
        pytest.param(("agent", "2026-12-08"), 20, False, id="while the live agent is on"),
        pytest.param(("judge", "2026-12-08"), 20, True, id="no such step"),
        pytest.param(("agent",), 20, True, id="no day"),
        pytest.param(("week", "2026-12-12"), 20, True, id="a week from the take-home week"),
        pytest.param(("week",), 20, False, id="the week while the live agent is on"),
    ],
)
def test_it_starts_nothing_when_it_should_not(
    tmp_path: pathlib.Path, args: tuple[str, ...], minute: int, paused: bool
) -> None:
    result, jobs = start(tmp_path, *args, minute=minute, paused=paused)

    assert result.returncode != 0
    assert jobs == []


def names(jobs: list[dict[str, Any]]) -> list[str]:
    """Which step each Job is: the second word of its name."""
    return [job["metadata"]["name"].split("-")[1] for job in jobs]


def test_missing_forecasts_are_made_and_checked_before_the_agent_starts(
    tmp_path: pathlib.Path,
) -> None:
    result, jobs = start(
        tmp_path,
        *("agent", "2026-12-08"),
        checks=(f"missing 2026-12-08T10:00Z\n{ALL_SAVED}", ALL_SAVED),
    )

    assert result.returncode == 0, result.stderr
    assert names(jobs) == ["check", "forecasts", "check", "agent"]


@pytest.mark.parametrize(
    ("checks", "steps"),
    [
        pytest.param(
            (f"missing 2026-12-08T10:00Z\n{ALL_SAVED}",) * 2,
            ["check", "forecasts", "check"],
            id="still missing after the forecasts",
        ),
        pytest.param(("",), ["check"], id="a check that said nothing"),
    ],
)
def test_the_agent_never_starts_without_every_forecast(
    tmp_path: pathlib.Path, checks: tuple[str, ...], steps: list[str]
) -> None:
    result, jobs = start(tmp_path, "agent", "2026-12-08", checks=checks)

    assert result.returncode != 0
    assert names(jobs) == steps


@pytest.mark.parametrize("ended", ["echo Failed", "exit 1"], ids=["failed", "deleted"])
def test_a_check_that_fails_or_is_deleted_stops_there(tmp_path: pathlib.Path, ended: str) -> None:
    result, jobs = start(tmp_path, "agent", "2026-12-08", ended=ended)

    assert result.returncode != 0
    assert names(jobs) == ["check"]
