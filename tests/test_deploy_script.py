"""scripts/deploy.sh: `--skip-collector` builds and migrates but never touches the collector."""

import os
import pathlib
import re
import shutil
import subprocess
import textwrap

REPO = pathlib.Path(__file__).resolve().parents[1]

FAKE_TERRAFORM = """\
#!/usr/bin/env bash
# `terraform -chdir=infra output -raw NAME` answers a made-up value named after NAME.
echo "terraform $*" >>"$FAKE_LOG"
echo "fake-${!#}"
"""

FAKE_DOCKER = """\
#!/usr/bin/env bash
# `docker buildx build ... --metadata-file F` writes a pushed image's digest to F.
echo "docker $*" >>"$FAKE_LOG"
previous=""
for word in "$@"; do
  if [[ "$previous" == --metadata-file ]]; then
    printf '{"containerimage.digest": "sha256:%064d"}' 1 >"$word"
  fi
  previous="$word"
done
"""

FAKE_GCLOUD = """\
#!/usr/bin/env bash
echo "gcloud $*" >>"$FAKE_LOG"
if [[ "$*" == *"info --format"* ]]; then echo "$FAKE_SDK"; fi
"""

FAKE_KUBECTL = """\
#!/usr/bin/env bash
# Logs each call; the migrate Job reports FAKE_JOB (Complete by default); nothing else prints.
echo "kubectl $*" >>"$FAKE_LOG"
case " $* " in
  *" config current-context "*) echo fake-context ;;
  *" get job "*) echo "${FAKE_JOB:-Complete} " ;;
  *" get namespace "*) echo namespace/velib ;;
esac
"""

FAKE_KUBECONFORM = """\
#!/usr/bin/env bash
cat >/dev/null
"""


def deploy(
    tmp_path: pathlib.Path, *args: str, **env: str
) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    """Run a copy of deploy.sh in a fresh clean Git repo with fake cloud tools.

    Returns its result and every call it made to a cloud tool, one per item, with
    the commit tag and the temporary file's path made the same on every run.
    """
    tmp_path.mkdir(parents=True, exist_ok=True)
    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True)
    shutil.copy(REPO / "scripts/deploy.sh", repo / "scripts/deploy.sh")
    shutil.copytree(REPO / "deploy/base", repo / "deploy/base")
    (repo / ".gitignore").write_text("deploy/overlays/live/\n")
    # Inside a Git hook, GIT_DIR and GIT_INDEX_FILE point at the real repository:
    # without them gone, `git init` here would rewrite the real repository's config.
    clean = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t"]
    for command in (["init", "-q"], ["add", "-A"], ["commit", "-q", "--no-verify", "-m", "x"]):
        subprocess.run([*git, *command], check=True, env=clean)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in (
        ("terraform", FAKE_TERRAFORM),
        ("docker", FAKE_DOCKER),
        ("gcloud", FAKE_GCLOUD),
        ("kubectl", FAKE_KUBECTL),
        ("kubeconform", FAKE_KUBECONFORM),
    ):
        fake = bin_dir / name
        fake.write_text(textwrap.dedent(body))
        fake.chmod(0o755)
    log = tmp_path / "calls.log"
    result = subprocess.run(
        ["/bin/bash", str(repo / "scripts/deploy.sh"), *args],
        capture_output=True,
        text=True,
        check=False,
        env={
            "PATH": f"{bin_dir}:/usr/bin:/bin",
            "HOME": str(tmp_path),
            "FAKE_LOG": str(log),
            "FAKE_SDK": str(bin_dir),
            **env,
        },
    )
    tag = subprocess.run(
        [*git, "rev-parse", "--short", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
        env=clean,
    ).stdout.strip()
    calls = log.read_text().splitlines() if log.exists() else []
    return result, [
        re.sub(r"--metadata-file \S+", "--metadata-file F", call.replace(tag, "TAG"))
        for call in calls
    ]


def collector_section(calls: list[str]) -> int:
    """Where the full deploy's collector step starts: its first call naming that step."""
    return next(number for number, call in enumerate(calls) if "velib/step=run" in call)


def test_a_full_deploy_builds_migrates_and_rolls_out_the_collector(
    tmp_path: pathlib.Path,
) -> None:
    result, calls = deploy(tmp_path)

    assert result.returncode == 0, result.stderr
    assert any(call.startswith("docker buildx build") for call in calls)
    migrate = calls.index(
        "kubectl --context fake-context apply -k deploy/overlays/live -l velib/step=migrate"
    )
    collector = collector_section(calls)
    assert migrate < collector
    assert calls[collector:] == [
        "kubectl --context fake-context apply -k deploy/overlays/live -l velib/step=run --dry-run=server",
        "kubectl --context fake-context diff -k deploy/overlays/live -l velib/step=run",
        "kubectl --context fake-context apply -k deploy/overlays/live -l velib/step=run",
        "kubectl --context fake-context -n velib rollout status deployment/collector --timeout=900s",
        "kubectl --context fake-context -n velib get pods -l app.kubernetes.io/name=collector -o wide",
    ]


def test_skip_collector_makes_exactly_the_full_deploy_s_calls_up_to_the_collector(
    tmp_path: pathlib.Path,
) -> None:
    _, full = deploy(tmp_path / "full")
    result, skipped = deploy(tmp_path / "skip", "--skip-collector")

    assert result.returncode == 0, result.stderr
    # The same build, setup, old-job delete, migrate and wait, in the same order, and
    # then nothing: no restart, scale, apply or wait that could touch a collector.
    assert skipped == full[: collector_section(full)]
    assert "Collector left as it is" in result.stdout


def test_skip_collector_still_fails_when_the_migration_fails(tmp_path: pathlib.Path) -> None:
    result, calls = deploy(tmp_path, "--skip-collector", FAKE_JOB="Failed")

    assert result.returncode == 1
    assert calls[-1].startswith("kubectl --context fake-context -n velib logs job/migrate-TAG")
    assert not any("velib/step=run" in call for call in calls)


def test_an_unknown_or_empty_argument_changes_nothing(tmp_path: pathlib.Path) -> None:
    for number, args in enumerate((["--skip-colector"], [""], ["--skip-collector", "x"])):
        result, calls = deploy(tmp_path / str(number), *args)

        assert result.returncode == 2, args
        assert calls == [], args
        assert not (tmp_path / str(number) / "repo/deploy/overlays/live").exists()
