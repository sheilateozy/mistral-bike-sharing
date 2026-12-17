"""The agent job's pod command: the agent hour, then the live score write, isolated."""

import datetime
import os
import pathlib
import signal
import sys
import time

import pytest
import structlog
import yaml

from velib.agent.job.run_hour import STOP_RUNS_AFTER
from velib.evals.saving import job_then_scores


def _python(code: str) -> list[str]:
    return [sys.executable, "-c", code]


def _read(path: pathlib.Path) -> str:
    return path.read_text() if path.exists() else ""


def _append(path: pathlib.Path, word: str, exit_code: int = 0) -> list[str]:
    return _python(
        f"import sys; open({str(path)!r}, 'a').write({word!r} + '\\n'); sys.exit({exit_code})"
    )


def test_the_writer_runs_after_the_agent_and_the_pod_exits_with_the_agents_code(
    tmp_path: pathlib.Path,
) -> None:
    order = tmp_path / "order"
    code = job_then_scores.run(_append(order, "agent", 3), _append(order, "writer"), 30)
    assert _read(order) == "agent\nwriter\n"
    assert code == 3


def test_a_failed_writer_is_logged_and_changes_nothing() -> None:
    with structlog.testing.capture_logs() as logs:
        code = job_then_scores.run(_python("pass"), _python("import sys; sys.exit(5)"), 30)
    assert code == 0
    assert [(one["event"], one.get("exit_code")) for one in logs] == [("eval_scores_failed", 5)]


def test_a_writer_killed_by_a_signal_is_logged_and_changes_nothing() -> None:
    """The likeliest real failure: the kernel's out-of-memory killer ends the writer
    with SIGKILL (Popen gives -9)."""
    killed = _python("import os, signal; os.kill(os.getpid(), signal.SIGKILL)")
    with structlog.testing.capture_logs() as logs:
        code = job_then_scores.run(_python("import sys; sys.exit(1)"), killed, 30)
    assert code == 1
    assert [(one["event"], one.get("exit_code")) for one in logs] == [
        ("eval_scores_failed", -signal.SIGKILL)
    ]


def test_a_writer_past_its_limit_is_killed_and_logged(tmp_path: pathlib.Path) -> None:
    pid_file = tmp_path / "pid"
    slow = _python(
        f"import os, pathlib, time; pathlib.Path({str(pid_file)!r}).write_text(str(os.getpid()));"
        " time.sleep(60)"
    )
    started = time.monotonic()
    with structlog.testing.capture_logs() as logs:
        code = job_then_scores.run(_python("pass"), slow, 1)
    assert time.monotonic() - started < 20
    assert code == 0
    assert [one["event"] for one in logs] == ["eval_scores_timed_out"]
    gone = False
    try:
        os.kill(int(pid_file.read_text()), 0)
    except ProcessLookupError:
        gone = True
    assert gone


def test_a_writer_that_cannot_start_is_logged_and_changes_nothing() -> None:
    with structlog.testing.capture_logs() as logs:
        code = job_then_scores.run(_python("import sys; sys.exit(2)"), ["/no/such/python"], 30)
    assert code == 2
    assert [(one["event"], one.get("error")) for one in logs] == [
        ("eval_scores_failed", "FileNotFoundError")
    ]


def test_an_agent_killed_by_a_signal_gives_the_shells_exit_code(tmp_path: pathlib.Path) -> None:
    order = tmp_path / "order"
    killed = _python("import os, signal; os.kill(os.getpid(), signal.SIGKILL)")
    code = job_then_scores.run(killed, _append(order, "writer"), 30)
    assert code == 128 + signal.SIGKILL
    assert _read(order) == "writer\n"


def _stops_its_parent(heard: pathlib.Path) -> list[str]:
    """A child that, once it can hear SIGTERM, sends one to this process (as Kubernetes
    would to the pod's first process) and records that it heard it passed on."""
    return _python(
        "import os, pathlib, signal, sys\n"
        f"signal.signal(signal.SIGTERM, lambda *_: (pathlib.Path({str(heard)!r}).touch(), sys.exit(0)))\n"
        "signal.alarm(10)\n"  # if the stop never comes, the child dies of SIGALRM
        "os.kill(os.getppid(), signal.SIGTERM)\n"
        "signal.pause()\n"
    )


def test_a_stop_during_the_agent_reaches_it_and_the_write_is_skipped(
    tmp_path: pathlib.Path,
) -> None:
    """The pod is being stopped (its deadline, or an eviction): the agent gets the
    SIGTERM, and the write isn't started; the next hour's run writes the rows."""
    heard, order = tmp_path / "heard", tmp_path / "order"
    with structlog.testing.capture_logs() as logs:
        code = job_then_scores.run(_stops_its_parent(heard), _append(order, "writer"), 30)
    assert heard.exists()
    assert code == 0
    assert _read(order) == ""
    assert [one["event"] for one in logs] == ["eval_scores_skipped"]


def test_a_stop_during_the_write_reaches_the_writer(tmp_path: pathlib.Path) -> None:
    heard = tmp_path / "heard"
    code = job_then_scores.run(_python("import sys; sys.exit(4)"), _stops_its_parent(heard), 30)
    assert heard.exists()
    assert code == 4


def test_the_stop_handler_before_the_run_is_put_back() -> None:
    def before(_signum: int, _frame: object) -> None:
        return None

    previous = signal.signal(signal.SIGTERM, before)
    try:
        job_then_scores.run(_python("pass"), _python("pass"), 30)
        assert signal.getsignal(signal.SIGTERM) is before
    finally:
        signal.signal(signal.SIGTERM, previous)


def test_any_os_error_starting_the_writer_is_logged_and_changes_nothing(
    tmp_path: pathlib.Path,
) -> None:
    """Not only a missing program: here the writer's path is a folder."""
    with structlog.testing.capture_logs() as logs:
        code = job_then_scores.run(_python("pass"), [str(tmp_path)], 30)
    assert code == 0
    assert [(one["event"], one.get("error")) for one in logs] == [
        ("eval_scores_failed", "PermissionError")
    ]


def test_the_pod_command_runs_the_agent_job_then_the_live_write(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[tuple[list[str], list[str], float]] = []

    def fake(agent: list[str], writer: list[str], writer_seconds: float) -> int:
        asked.append((list(agent), list(writer), writer_seconds))
        return 7

    monkeypatch.setattr(job_then_scores, "run", fake)
    monkeypatch.setattr(sys, "argv", ["job_then_scores", "--clock", "2026-12-16T10:00:00+00:00"])
    with pytest.raises(SystemExit) as stopped:
        job_then_scores.main()
    assert stopped.value.code == 7
    assert asked == [
        (
            [sys.executable, "-m", "velib.agent.job", "--clock", "2026-12-16T10:00:00+00:00"],
            [sys.executable, "-m", "velib.evals", "--write-scores", "--live"],
            job_then_scores.WRITER_SECONDS,
        )
    ]


def test_the_agent_jobs_pod_runs_this_command_and_its_deadline_has_room_for_the_write() -> None:
    """The agent hour keeps its time as before: from the start at 8 past to the agent
    runs' stop at 35 past, plus a minute to save the runs still going as failed. The score write's
    180 s and a minute of room come on top: 1,920 s, stopped at 40 past."""
    repo = pathlib.Path(__file__).resolve().parents[3]
    manifest = yaml.safe_load((repo / "deploy/agent-job/cronjob.yaml").read_text())
    job = manifest["spec"]["jobTemplate"]["spec"]
    [container] = job["template"]["spec"]["containers"]
    assert container["command"] == ["python", "-m", "velib.evals.saving.job_then_scores"]
    # The live week only: 12 to 18 December, Paris time. A whole hour behind UTC, so
    # 8 past Paris is 8 past UTC; the first clock is 00:00 Paris on the 12th.
    assert (manifest["spec"]["schedule"], manifest["spec"]["timeZone"]) == (
        "8 * 12-18 12 *",
        "Europe/Paris",
    )
    assert job_then_scores.WRITER_SECONDS == 180
    agent_hour = STOP_RUNS_AFTER - datetime.timedelta(minutes=8) + datetime.timedelta(minutes=1)
    expected = int(agent_hour.total_seconds()) + job_then_scores.WRITER_SECONDS + 60
    assert job["activeDeadlineSeconds"] == expected == 1920


def test_the_last_score_write_runs_alone_after_the_live_week_with_30_minutes() -> None:
    """At 01:25 Paris on 19 December, once the 18th's last hour is built (about 01:07):
    the live write alone, no agent job and no forecast wait, judging every live run
    left. Its budget leaves 2 minutes of the Job's 30 for the start and the stop."""
    repo = pathlib.Path(__file__).resolve().parents[3]
    folder = repo / "deploy/agent-job"
    manifest = yaml.safe_load((folder / "final-scores.yaml").read_text())
    assert (
        "final-scores.yaml"
        in yaml.safe_load((folder / "kustomization.yaml").read_text())["resources"]
    )
    assert (manifest["kind"], manifest["spec"]["schedule"], manifest["spec"]["timeZone"]) == (
        "CronJob",
        "25 1 19 12 *",
        "Europe/Paris",
    )
    job = manifest["spec"]["jobTemplate"]["spec"]
    [container] = job["template"]["spec"]["containers"]
    budget = container["command"][container["command"].index("--seconds") + 1]
    assert container["command"] == [
        "python", "-m", "velib.evals", "--write-scores", "--live", "--all-runs",
        "--seconds", budget,
    ]  # fmt: skip
    assert job["activeDeadlineSeconds"] == 1800
    assert int(budget) == 1800 - 120
    read = {
        (env["valueFrom"]["secretKeyRef"]["name"], env["valueFrom"]["secretKeyRef"]["key"])
        for env in container["env"]
        if "secretKeyRef" in env.get("valueFrom", {})
    }
    assert read == {("velib-db-agent", "password"), ("agent-job-keys", "ANTHROPIC_API_KEY")}
