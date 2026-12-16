"""scripts/deploy.sh: `--skip-collector` builds and migrates but never touches the collector."""

import os
import pathlib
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
# Logs each call; the migrate Job reports Complete; nothing else prints.
echo "kubectl $*" >>"$FAKE_LOG"
case " $* " in
  *" config current-context "*) echo fake-context ;;
  *" get job "*) echo "Complete " ;;
  *" get namespace "*) echo namespace/velib ;;
esac
"""

FAKE_KUBECONFORM = """\
#!/usr/bin/env bash
cat >/dev/null
"""


def deploy(tmp_path: pathlib.Path, *args: str) -> tuple[subprocess.CompletedProcess[str], str]:
    """Run a copy of deploy.sh in a fresh clean Git repo with fake cloud tools; its result and calls."""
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
        },
    )
    return result, log.read_text() if log.exists() else ""


def test_a_full_deploy_builds_migrates_and_rolls_out_the_collector(
    tmp_path: pathlib.Path,
) -> None:
    result, calls = deploy(tmp_path)

    assert result.returncode == 0, result.stderr
    assert "docker buildx build" in calls
    assert "apply -k deploy/overlays/live -l velib/step=migrate" in calls
    assert "apply -k deploy/overlays/live -l velib/step=run" in calls
    assert "rollout status deployment/collector" in calls


def test_skip_collector_builds_and_migrates_but_never_touches_the_collector(
    tmp_path: pathlib.Path,
) -> None:
    result, calls = deploy(tmp_path, "--skip-collector")

    assert result.returncode == 0, result.stderr
    assert "docker buildx build" in calls
    assert "apply -k deploy/overlays/live -l velib/step=migrate" in calls
    # Neither a dry run, a diff nor an apply of the collector's step, and no wait on it.
    assert "velib/step=run" not in calls
    assert "deployment/collector" not in calls
    assert "Collector left as it is" in result.stdout


def test_an_unknown_argument_changes_nothing(tmp_path: pathlib.Path) -> None:
    result, calls = deploy(tmp_path, "--skip-colector")

    assert result.returncode == 2
    assert calls == ""
    assert os.path.exists(tmp_path / "repo/deploy/overlays/live") is False
