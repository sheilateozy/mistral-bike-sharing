"""The agent job's pod command: the agent hour, then the live score write, isolated."""

import pathlib
import signal
import sys
import time

import pytest
import structlog
import yaml

from velib.agent.evals import job_then_scores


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


def test_a_writer_past_its_limit_is_stopped_and_logged() -> None:
    started = time.monotonic()
    with structlog.testing.capture_logs() as logs:
        code = job_then_scores.run(_python("pass"), _python("import time; time.sleep(60)"), 1)
    assert time.monotonic() - started < 20
    assert code == 0
    assert [one["event"] for one in logs] == ["eval_scores_timed_out"]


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


def test_a_stop_from_kubernetes_reaches_the_agent(tmp_path: pathlib.Path) -> None:
    """Kubernetes sends SIGTERM to the pod's first process, this command: the agent,
    still running, gets it as it would have without the wrapper. Here the agent sends
    that SIGTERM itself, to this process, once it is ready to hear it."""
    heard = tmp_path / "heard"
    agent = _python(
        "import os, pathlib, signal, sys\n"
        f"signal.signal(signal.SIGTERM, lambda *_: (pathlib.Path({str(heard)!r}).touch(), sys.exit(0)))\n"
        "signal.alarm(10)\n"  # if the stop never comes, the agent dies of SIGALRM
        "os.kill(os.getppid(), signal.SIGTERM)\n"
        "signal.pause()\n"
    )
    code = job_then_scores.run(agent, _python("pass"), 30)
    assert heard.exists()
    assert code == 0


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
            [sys.executable, "-m", "velib.agent.evals", "--write-scores", "--live"],
            job_then_scores.WRITER_SECONDS,
        )
    ]


def test_the_agent_jobs_pod_runs_this_command_and_its_deadline_has_room_for_the_write() -> None:
    """The agent hour keeps its 28 minutes (8 to 36 past); the score write's limit and a
    minute of room come on top, and the run still ends before 52 past."""
    repo = pathlib.Path(__file__).resolve().parents[2]
    manifest = yaml.safe_load((repo / "deploy/agent-job/cronjob.yaml").read_text())
    job = manifest["spec"]["jobTemplate"]["spec"]
    [container] = job["template"]["spec"]["containers"]
    assert container["command"] == ["python", "-m", "velib.agent.evals.job_then_scores"]
    assert manifest["spec"]["schedule"] == "8 * * * *"
    deadline = job["activeDeadlineSeconds"]
    assert deadline - 28 * 60 >= job_then_scores.WRITER_SECONDS + 60
    assert 8 * 60 + deadline <= 52 * 60
