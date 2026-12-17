"""scripts/logins/agent_db_secret.sh: the agent login's password goes into the Kubernetes Secret, or nothing does."""

import os
import pathlib
import secrets
import subprocess
import textwrap

import pytest

REPO = pathlib.Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts/logins/agent_db_secret.sh"

FAKE_GCLOUD = """\
#!/usr/bin/env bash
# Answers `gcloud secrets versions access` from FAKE_PASSWORD, or fails when FAKE_GCLOUD_FAILS.
if [[ -n "${FAKE_GCLOUD_FAILS:-}" ]]; then
  echo "ERROR: PERMISSION_DENIED" >&2
  exit 1
fi
printf '%s' "${FAKE_PASSWORD:-}"
"""

FAKE_KUBECTL = """\
#!/usr/bin/env bash
# Logs each call; `get` answers from FAKE_STORED (unset: no Secret), `create` keeps its stdin.
echo "$*" >>"$FAKE_LOG"
case " $* " in
  *" get secret "*"-o name"*)
    if [[ -n "${FAKE_STORED+set}" ]]; then echo "secret/velib-db-agent"; fi ;;
  *" get secret "*"jsonpath"*)
    printf '%s' "${FAKE_STORED:-}" ;;
  *" create secret "*)
    cat >"$FAKE_CREATED" ;;
esac
"""


def run(tmp_path: pathlib.Path, **env: str) -> subprocess.CompletedProcess[str]:
    """Run the script with fake gcloud and kubectl first on the PATH."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    for name, body in (("gcloud", FAKE_GCLOUD), ("kubectl", FAKE_KUBECTL)):
        fake = bin_dir / name
        fake.write_text(textwrap.dedent(body))
        fake.chmod(0o755)
    return subprocess.run(
        ["/bin/bash", str(SCRIPT), "the-project", "velib-db-agent-password", "the-context"],
        capture_output=True,
        text=True,
        check=False,
        env={
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "FAKE_LOG": str(tmp_path / "calls.log"),
            "FAKE_CREATED": str(tmp_path / "created"),
            **env,
        },
    )


def calls(tmp_path: pathlib.Path) -> str:
    """Every kubectl call the script made, one per line; empty if none."""
    log = tmp_path / "calls.log"
    return log.read_text() if log.exists() else ""


def test_the_password_goes_into_a_new_secret_through_stdin_and_is_never_printed(
    tmp_path: pathlib.Path,
) -> None:
    made = secrets.token_hex(16)  # made here, so no password sits in the file
    result = run(tmp_path, FAKE_PASSWORD=made)

    assert result.returncode == 0, result.stderr
    assert (tmp_path / "created").read_text() == made
    assert made not in result.stdout + result.stderr + calls(tmp_path)
    assert "--context the-context -n velib create secret generic velib-db-agent" in calls(tmp_path)


@pytest.mark.parametrize(
    "env",
    [{"FAKE_GCLOUD_FAILS": "1"}, {"FAKE_PASSWORD": ""}],
    ids=["secret-manager-fails", "empty-password"],
)
def test_no_secret_is_made_when_the_password_cannot_be_read(
    tmp_path: pathlib.Path, env: dict[str, str]
) -> None:
    result = run(tmp_path, **env)

    assert result.returncode != 0
    assert " create " not in calls(tmp_path)
    assert not (tmp_path / "created").exists()


def test_a_secret_with_a_password_is_kept(tmp_path: pathlib.Path) -> None:
    result = run(tmp_path, FAKE_STORED="YWJj", FAKE_PASSWORD=secrets.token_hex(8))

    assert result.returncode == 0, result.stderr
    assert " create " not in calls(tmp_path)
    assert "Kept" in result.stdout


def test_a_secret_with_an_empty_password_is_refused_not_kept(tmp_path: pathlib.Path) -> None:
    result = run(tmp_path, FAKE_STORED="", FAKE_PASSWORD=secrets.token_hex(8))

    assert result.returncode != 0
    assert " create " not in calls(tmp_path)
    assert "delete secret velib-db-agent" in result.stderr
