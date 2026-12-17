"""scripts/logins/agent_job_secrets.sh: the station login's password and the API keys go into Secrets, or nothing does."""

import importlib.util
import os
import pathlib
import re
import secrets
import subprocess
import textwrap

import pytest
import yaml

REPO = pathlib.Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts/logins/agent_job_secrets.sh"

FAKE_GCLOUD = """\
#!/usr/bin/env bash
# Answers `gcloud secrets versions access` from FAKE_PASSWORD, or fails when FAKE_GCLOUD_FAILS.
echo "$*" >>"$FAKE_LOG"
if [[ -n "${FAKE_GCLOUD_FAILS:-}" ]]; then
  echo "ERROR: PERMISSION_DENIED" >&2
  exit 1
fi
printf '%s' "${FAKE_PASSWORD:-}"
"""

FAKE_KUBECTL = """\
#!/usr/bin/env bash
# Logs each call. A Secret exists when FAKE_HAS lists its name; `get ... jsonpath`
# answers a key from FAKE_STORED_<KEY>; `create` keeps its stdin under the Secret's name.
echo "$*" >>"$FAKE_LOG"
name=""
for word in "$@"; do
  case "$word" in velib-db-llm-station | agent-job-keys) name="$word" ;; esac
done
case " $* " in
  *" get secret "*"-o name"*)
    if [[ " ${FAKE_HAS:-} " == *" $name "* ]]; then echo "secret/$name"; fi ;;
  *" get secret "*"jsonpath"*)
    last="${!#}"
    key="${last##*.data.}"
    key="${key%%\\}*}"
    var="FAKE_STORED_${key}"
    printf '%s' "${!var:-}" ;;
  *" create secret "*)
    cat >"$FAKE_CREATED/$name" ;;
esac
"""


def run(
    tmp_path: pathlib.Path, keys: str = "", env_file: pathlib.Path | None = None, **env: str
) -> subprocess.CompletedProcess[str]:
    """Run the script with fake gcloud and kubectl first on the PATH, and `keys` on stdin.

    With `env_file`, its path is the script's third argument.
    """
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    (tmp_path / "created").mkdir(exist_ok=True)
    for name, body in (("gcloud", FAKE_GCLOUD), ("kubectl", FAKE_KUBECTL)):
        fake = bin_dir / name
        fake.write_text(textwrap.dedent(body))
        fake.chmod(0o755)
    return subprocess.run(
        ["/bin/bash", str(SCRIPT), "the-project", "the-context"]
        + ([str(env_file)] if env_file else []),
        input=keys,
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
    """Every gcloud and kubectl call the script made, one per line; empty if none."""
    log = tmp_path / "calls.log"
    return log.read_text() if log.exists() else ""


def created(tmp_path: pathlib.Path) -> dict[str, str]:
    """What each made Secret was given on stdin, by name."""
    # Bytes, so a stray carriage return isn't hidden by text mode's newline handling.
    return {path.name: path.read_bytes().decode() for path in (tmp_path / "created").iterdir()}


def test_both_secrets_are_made_through_stdin_and_nothing_is_printed(
    tmp_path: pathlib.Path,
) -> None:
    # Made here, so no secret sits in the file.
    password, mistral, exa, anthropic = (secrets.token_hex(16) for _ in range(4))

    result = run(tmp_path, keys=f"{mistral}\n{exa}\n{anthropic}\n", FAKE_PASSWORD=password)

    assert result.returncode == 0, result.stderr
    assert created(tmp_path) == {
        "velib-db-llm-station": password,
        "agent-job-keys": (
            f"MISTRAL_API_KEY={mistral}\nEXA_API_KEY={exa}\nANTHROPIC_API_KEY={anthropic}\n"
        ),
    }
    shown = result.stdout + result.stderr + calls(tmp_path)
    assert not any(value in shown for value in (password, mistral, exa, anthropic))
    assert "--secret velib-db-llm_station-password" in calls(tmp_path)
    assert "--context the-context -n velib create secret generic agent-job-keys" in calls(tmp_path)


@pytest.mark.parametrize(
    "env",
    [{"FAKE_GCLOUD_FAILS": "1"}, {"FAKE_PASSWORD": ""}],
    ids=["secret-manager-fails", "empty-password"],
)
def test_nothing_is_made_when_the_password_cannot_be_read(
    tmp_path: pathlib.Path, env: dict[str, str]
) -> None:
    result = run(tmp_path, "m\ne\n", None, **env)

    assert result.returncode != 0
    assert " create " not in calls(tmp_path)
    assert created(tmp_path) == {}


@pytest.mark.parametrize("keys", ["", "only-mistral\n", "\nonly-exa\n", "m\ne\n", "m\ne\n\n"])
def test_the_keys_secret_is_not_made_from_an_empty_key(tmp_path: pathlib.Path, keys: str) -> None:
    result = run(tmp_path, keys=keys, FAKE_HAS="velib-db-llm-station", FAKE_STORED_password="YWJj")

    assert result.returncode != 0
    assert " create " not in calls(tmp_path)


def test_secrets_that_hold_every_key_are_kept(tmp_path: pathlib.Path) -> None:
    result = run(
        tmp_path,
        FAKE_HAS="velib-db-llm-station agent-job-keys",
        FAKE_STORED_password="YWJj",
        FAKE_STORED_MISTRAL_API_KEY="bQ==",
        FAKE_STORED_EXA_API_KEY="ZQ==",
        FAKE_STORED_ANTHROPIC_API_KEY="YQ==",
    )

    assert result.returncode == 0, result.stderr
    assert " create " not in calls(tmp_path)
    assert "secrets versions access" not in calls(tmp_path)
    assert result.stdout.count("Kept") == 2


def test_a_secret_with_an_empty_key_is_refused_not_kept(tmp_path: pathlib.Path) -> None:
    result = run(
        tmp_path,
        keys="m\ne\n",
        FAKE_HAS="velib-db-llm-station agent-job-keys",
        FAKE_STORED_password="YWJj",
        FAKE_STORED_MISTRAL_API_KEY="bQ==",
    )

    assert result.returncode != 0
    assert " create " not in calls(tmp_path)
    assert "delete secret agent-job-keys" in result.stderr


def test_a_keys_secret_made_before_the_anthropic_key_is_refused_not_kept(
    tmp_path: pathlib.Path,
) -> None:
    """agent-job-keys from before the judges holds two keys: the pod would start without
    the third, so it must be made again with all three."""
    result = run(
        tmp_path,
        keys="m\ne\na\n",
        FAKE_HAS="velib-db-llm-station agent-job-keys",
        FAKE_STORED_password="YWJj",
        FAKE_STORED_MISTRAL_API_KEY="bQ==",
        FAKE_STORED_EXA_API_KEY="ZQ==",
    )

    assert result.returncode != 0
    assert " create " not in calls(tmp_path)
    assert "its ANTHROPIC_API_KEY is empty" in result.stderr


def _env_file(tmp_path: pathlib.Path, text: str) -> pathlib.Path:
    """A .env file holding `text`."""
    path = tmp_path / "dot.env"
    path.write_text(text)
    return path


@pytest.mark.parametrize(
    "line",
    [
        "MISTRAL_API_KEY={mistral}",
        'export MISTRAL_API_KEY="{mistral}"',
        "MISTRAL_API_KEY='{mistral}'\r",
        "MISTRAL_API_KEY={mistral} # the prod key",
        'MISTRAL_API_KEY="{mistral}" # quoted, then a comment',
    ],
    ids=["plain", "export-double-quoted", "single-quoted-crlf", "comment", "quoted-comment"],
)
def test_the_keys_can_come_from_a_dot_env_file_with_nothing_typed(
    tmp_path: pathlib.Path, line: str
) -> None:
    mistral, exa, anthropic = (secrets.token_hex(16) for _ in range(3))
    env_file = _env_file(
        tmp_path,
        f"# keys\nOTHER=x\n{line.format(mistral=mistral)}\n\nEXA_API_KEY={exa}\nDATABASE_URL=y\n"
        f"ANTHROPIC_API_KEY={anthropic}\n",
    )

    result = run(
        tmp_path,
        keys="typed-mistral\ntyped-exa\ntyped-anthropic\n",
        env_file=env_file,
        FAKE_HAS="velib-db-llm-station",
        FAKE_STORED_password="YWJj",
    )

    assert result.returncode == 0, result.stderr
    assert created(tmp_path) == {
        "agent-job-keys": (
            f"MISTRAL_API_KEY={mistral}\nEXA_API_KEY={exa}\nANTHROPIC_API_KEY={anthropic}\n"
        ),
    }
    shown = result.stdout + result.stderr + calls(tmp_path)
    assert mistral not in shown
    assert exa not in shown
    assert anthropic not in shown
    assert str(env_file) not in calls(tmp_path)


@pytest.mark.parametrize(
    "text",
    [
        "EXA_API_KEY=e\nANTHROPIC_API_KEY=a\n",
        "MISTRAL_API_KEY=\nEXA_API_KEY=e\nANTHROPIC_API_KEY=a\n",
        "MISTRAL_API_KEY=m\nEXA_API_KEY=''\nANTHROPIC_API_KEY=a\n",
        "MISTRAL_API_KEY=m\nEXA_API_KEY=e\n",
    ],
    ids=["mistral-missing", "mistral-empty", "exa-empty-quotes", "anthropic-missing"],
)
def test_a_dot_env_file_missing_a_key_makes_nothing(tmp_path: pathlib.Path, text: str) -> None:
    result = run(
        tmp_path,
        keys="typed-mistral\ntyped-exa\ntyped-anthropic\n",
        env_file=_env_file(tmp_path, text),
        FAKE_HAS="velib-db-llm-station",
        FAKE_STORED_password="YWJj",
    )

    assert result.returncode != 0
    assert " create " not in calls(tmp_path)
    assert "agent-job-keys was not made" in result.stderr


def test_a_dot_env_file_that_is_not_there_makes_nothing(tmp_path: pathlib.Path) -> None:
    result = run(tmp_path, keys="m\ne\n", env_file=tmp_path / "nowhere.env", FAKE_PASSWORD="p")

    assert result.returncode != 0
    assert "nowhere.env is not a file" in result.stderr
    assert calls(tmp_path) == ""


def test_a_key_pasted_with_windows_line_ends_is_stored_without_them(tmp_path: pathlib.Path) -> None:
    mistral, exa, anthropic = (secrets.token_hex(16) for _ in range(3))

    result = run(
        tmp_path,
        keys=f"{mistral}\r\n{exa}\r\n{anthropic}\r\n",
        FAKE_HAS="velib-db-llm-station",
        FAKE_STORED_password="YWJj",
    )

    assert result.returncode == 0, result.stderr
    assert created(tmp_path) == {
        "agent-job-keys": (
            f"MISTRAL_API_KEY={mistral}\nEXA_API_KEY={exa}\nANTHROPIC_API_KEY={anthropic}\n"
        ),
    }


def test_the_cronjob_reads_the_secrets_this_script_and_agent_db_secret_make() -> None:
    manifest = yaml.safe_load((REPO / "deploy/agent-job/cronjob.yaml").read_text())
    pod = manifest["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    read = {
        (env["valueFrom"]["secretKeyRef"]["name"], env["valueFrom"]["secretKeyRef"]["key"])
        for container in pod["containers"]
        for env in container.get("env", [])
        if "secretKeyRef" in env.get("valueFrom", {})
    }
    assert read == {
        ("velib-db-agent", "password"),
        ("velib-db-llm-station", "password"),
        ("agent-job-keys", "MISTRAL_API_KEY"),
        ("agent-job-keys", "EXA_API_KEY"),
        ("agent-job-keys", "ANTHROPIC_API_KEY"),
    }
    script = SCRIPT.read_text()
    assert 'already_there velib-db-llm-station "$password_key"' in script
    assert "already_there agent-job-keys MISTRAL_API_KEY EXA_API_KEY ANTHROPIC_API_KEY" in script
    assert "velib-db-agent" in (REPO / "scripts/logins/agent_db_secret.sh").read_text()


def test_the_agent_s_sql_runs_as_llm_station_which_terraform_makes_in_the_station_role() -> None:
    manifest = yaml.safe_load((REPO / "deploy/agent-job/cronjob.yaml").read_text())
    (agent,) = manifest["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"]
    env = {item["name"]: item for item in agent["env"]}
    assert env["LLM_DATABASE_URL"]["value"].startswith(
        "postgresql+psycopg://llm_station:$(LLM_STATION_DB_PASSWORD)@"
    )
    assert env["LLM_STATION_DB_PASSWORD"]["valueFrom"]["secretKeyRef"]["name"] == (
        "velib-db-llm-station"
    )
    assert "llm_replay" not in yaml.safe_dump(agent)
    logins = (REPO / "infra/logins.tf").read_text()
    assert re.search(r'^\s*llm_station\s*=\s*"llm_asof_station_ro"$', logins, re.MULTILINE)
    # Terraform names the secret after the login; this script reads that name.
    assert 'secret_id = "velib-db-${each.key}-password"' in logins
    assert "--secret velib-db-llm_station-password" in SCRIPT.read_text()


def test_check_logins_reads_the_station_password_and_checks_the_station_login() -> None:
    # main() itself needs the live tunnel; tests/database/test_asof_station_role.py runs its checks.
    shell = (REPO / "scripts/logins/check_logins.sh").read_text()
    python = (REPO / "scripts/logins/check_logins.py").read_text()
    assert '--secret "$(jq -r .llm_station <<<"$secrets")"' in shell
    # The two logins the hourly design dropped are neither read nor checked any more.
    assert ".llm <<<" not in shell
    assert ".llm_replay <<<" not in shell
    assert "agent_password, station_password = sys.stdin.read().split()" in python
    assert 'asof_checks(station, "llm_station", "llm_asof_station_ro")' in python
    assert 'passes_the_start_up_check(url("llm_station", station_password))' in python
    # The retired logins are checked from the catalog, as the agent login: no password.
    assert "results += retired_login_checks(agent)" in python


def test_every_login_terraform_makes_gets_a_connection_cap() -> None:
    spec = importlib.util.spec_from_file_location(
        "limit_login_connections", REPO / "scripts/logins/limit_login_connections.py"
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    block = re.search(
        r"password_logins = \{(.*?)\}", (REPO / "infra/logins.tf").read_text(), re.DOTALL
    )
    assert block is not None
    logins = set(re.findall(r"^\s*(\w+)\s*=", block.group(1), re.MULTILINE))
    assert set(module.LIMITS) == logins
    # The read-back lists the same logins, so a missing cap shows as a mismatch.
    listed = re.search(
        r"WHERE rolname IN \(([^)]*)\)",
        (REPO / "scripts/logins/limit_login_connections.py").read_text(),
    )
    assert listed is not None
    assert set(re.findall(r"'(\w+)'", listed.group(1))) == logins


def test_terraform_makes_only_the_logins_in_use() -> None:
    # llm and llm_replay lost their roles in revision 4e7b65011bee. Terraform must
    # not list them: it would grant the dropped roles again on any later apply.
    block = re.search(
        r"password_logins = \{(.*?)\}", (REPO / "infra/logins.tf").read_text(), re.DOTALL
    )
    assert block is not None
    assert set(re.findall(r"^\s*(\w+)\s*=", block.group(1), re.MULTILINE)) == {
        "agent",
        "llm_station",
        "web",
    }
