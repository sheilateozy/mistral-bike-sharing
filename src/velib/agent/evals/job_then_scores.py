"""The agent job's pod command: the agent hour, then the live score write.

`python -m velib.agent.evals.job_then_scores [agent job arguments]` runs the agent
job (`python -m velib.agent.job`) exactly as before, as a child process. When it
has ended, whatever its result, it runs the score writer for the live set
(`python -m velib.agent.evals --write-scores --live`) as a second child, on the
same node, which is already up for the hour. The writer writes the score rows first,
then judges the live runs of the last 24 hours that have no row yet, until shortly
before `WRITER_SECONDS` run out.

The writer can never change the agent hour's result. The command exits with the
agent job's exit code (128 plus the signal's number if a signal ended it, as a
shell gives), so Kubernetes retries the hour on the same failures as before. A
retry starts once the write after the failed try has ended, up to `WRITER_SECONDS`
later, so it has that much less time before the agent runs stop at 35 past. A
writer that fails or runs past `WRITER_SECONDS` is logged (`eval_scores_failed`,
`eval_scores_timed_out`) and stopped, and nothing else happens: the next hour's
run scores the whole live set again, so it writes this hour's rows too.

Kubernetes stops a pod (its deadline, or an eviction) by sending SIGTERM to its
first process, this one, and SIGKILL 30 seconds later. The SIGTERM is passed on to
the child that is running. An agent job that gets it stops at once; before, as the
first process with no handler, it ignored it until the SIGKILL. Either way the
Job's retry runs the hour again. Once a SIGTERM has come, the write isn't started
(`eval_scores_skipped`).
"""

import signal
import subprocess
import sys
from collections.abc import Sequence
from types import FrameType
from typing import Final

import structlog

from velib.logs import configure_logging

log = structlog.get_logger()

AGENT: Final = ("-m", "velib.agent.job")
WRITER: Final = ("-m", "velib.agent.evals", "--write-scores", "--live")
# Measured on scratch for a live-sized set (264 hourly clocks, ten stations): about
# 14 s waiting on the database and 5 s of CPU. The agent container has 0.15 CPU, so
# about 35 s of CPU there, more on a slower cloud core: 60 to 80 s in all after 1.5
# weeks of hours. About twice that. The agent job's activeDeadlineSeconds makes room
# for it (deploy/agent-job/cronjob.yaml).
WRITER_SECONDS: Final = 180


def run(agent: Sequence[str], writer: Sequence[str], writer_seconds: float) -> int:
    """Run `agent`, then `writer` for at most `writer_seconds`; give the agent's exit code."""
    running: list[subprocess.Popen[bytes]] = []
    stopping: list[int] = []

    def pass_on(signum: int, _frame: FrameType | None) -> None:
        stopping.append(signum)
        for child in running:
            child.send_signal(signum)

    previous = signal.signal(signal.SIGTERM, pass_on)
    try:
        child = subprocess.Popen(agent)
        running[:] = [child]
        code = _exit_code(child.wait())
        if stopping:
            log.error("eval_scores_skipped", why="the pod is being stopped")
        else:
            _write(writer, writer_seconds, running)
        return code
    finally:
        signal.signal(signal.SIGTERM, previous)


def _write(
    writer: Sequence[str], writer_seconds: float, running: list[subprocess.Popen[bytes]]
) -> None:
    """Run the writer for at most `writer_seconds`; log, never raise, if it fails or overruns."""
    written = _start(writer)
    if isinstance(written, OSError):
        log.error("eval_scores_failed", error=type(written).__name__, detail=str(written))
        return
    running[:] = [written]
    code = _wait(written, writer_seconds)
    if code is None:
        log.error("eval_scores_timed_out", seconds=writer_seconds)
    elif code != 0:
        log.error("eval_scores_failed", exit_code=code)


def _start(command: Sequence[str]) -> subprocess.Popen[bytes] | OSError:
    """The started child, or the error that kept it from starting."""
    try:
        return subprocess.Popen(command)
    except OSError as error:
        return error


def _wait(child: subprocess.Popen[bytes], seconds: float) -> int | None:
    """The child's exit code, or None if it ran past `seconds` (it is then killed)."""
    try:
        return child.wait(timeout=seconds)
    except subprocess.TimeoutExpired:
        child.kill()
        child.wait()
        return None


def _exit_code(code: int) -> int:
    """A child's exit code as a shell gives it: 128 plus the signal's number for a signal."""
    return code if code >= 0 else 128 - code


def main() -> None:
    """Run the agent job with this command's arguments, then the live score write."""
    configure_logging("INFO")
    sys.exit(
        run([sys.executable, *AGENT, *sys.argv[1:]], [sys.executable, *WRITER], WRITER_SECONDS)
    )


if __name__ == "__main__":
    main()
