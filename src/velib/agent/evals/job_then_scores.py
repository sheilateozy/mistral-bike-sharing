"""The agent job's pod command: the agent hour, then the live score write.

`python -m velib.agent.evals.job_then_scores [agent job arguments]` runs the agent
job (`python -m velib.agent.job`) exactly as before, as a child process. When it
has ended, whatever its result, it runs the score writer for the live set
(`python -m velib.agent.evals --write-scores --live`) as a second child, on the
same node, which is already up for the hour.

The writer can never change the agent hour's result. The command exits with the
agent job's exit code (128 plus the signal's number if a signal ended it, as a
shell gives), so Kubernetes retries the hour exactly when it would have before. A
writer that fails or runs past `WRITER_SECONDS` is logged (`eval_scores_failed`,
`eval_scores_timed_out`) and stopped, and nothing else happens: the next hour's
run scores the whole live set again, so it writes this hour's rows too.

Kubernetes stops a pod by sending SIGTERM to its first process, this one. It is
passed on to the child that is running, so the agent job is stopped as it was
when it was the first process.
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

    def pass_on(signum: int, _frame: FrameType | None) -> None:
        for child in running:
            child.send_signal(signum)

    previous = signal.signal(signal.SIGTERM, pass_on)
    try:
        child = subprocess.Popen(agent)
        running[:] = [child]
        code = _exit_code(child.wait())
        _write(writer, writer_seconds, running)
        return code
    finally:
        signal.signal(signal.SIGTERM, previous)


def _write(
    writer: Sequence[str], writer_seconds: float, running: list[subprocess.Popen[bytes]]
) -> None:
    """Run the writer for at most `writer_seconds`; log, never raise, if it fails or overruns."""
    try:
        written = subprocess.Popen(writer)
    except OSError as error:
        failed: str = type(error).__name__
    else:
        running[:] = [written]
        try:
            written_code = written.wait(timeout=writer_seconds)
        except subprocess.TimeoutExpired:
            written.kill()
            written.wait()
            failed = "timed_out"
        else:
            if written_code == 0:
                return
            log.error("eval_scores_failed", exit_code=written_code)
            return
    if failed == "timed_out":
        log.error("eval_scores_timed_out", seconds=writer_seconds)
    else:
        log.error("eval_scores_failed", error=failed)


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
