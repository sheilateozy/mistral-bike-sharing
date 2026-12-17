"""scripts/release/deploy.sh: `--skip-collector` builds and migrates but never touches the collector."""

import os
import pathlib
import re
import shutil
import subprocess
from typing import NamedTuple

REPO = pathlib.Path(__file__).resolve().parents[2]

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
# Logs each call; the migrate Job reports FAKE_JOB (Complete by default); a collector is
# already there; nothing else prints.
echo "kubectl $*" >>"$FAKE_LOG"
case " $* " in
  *" kustomize "*) cat "${!#}/kustomization.yaml" ;;
  *" config current-context "*) echo fake-context ;;
  *" get job "*) echo "${FAKE_JOB:-Complete} " ;;
  *" get namespace "*) echo namespace/velib ;;
  *" get deployment collector "*) echo deployment.apps/collector ;;
esac
"""

FAKE_KUBECONFORM = """\
#!/usr/bin/env bash
# Logs its call and how many lines it was given to check.
echo "kubeconform $* <<< $(wc -l | tr -d ' ') lines" >>"$FAKE_LOG"
"""


class Deployed(NamedTuple):
    """One run of deploy.sh: its result, its calls and the overlay it left.

    In `calls` and `overlay` the commit tag reads TAG and the temporary file's
    path reads F, so two runs from two repos compare equal when they did the same.
    """

    result: subprocess.CompletedProcess[str]
    calls: list[str]
    overlay: str | None


def deploy(tmp_path: pathlib.Path, *args: str, **env: str) -> Deployed:
    """Run a copy of deploy.sh in a fresh clean Git repo with fake cloud tools."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    repo = tmp_path / "repo"
    (repo / "scripts/release").mkdir(parents=True)
    shutil.copy(REPO / "scripts/release/deploy.sh", repo / "scripts/release/deploy.sh")
    shutil.copytree(REPO / "deploy/base", repo / "deploy/base")
    (repo / ".gitignore").write_text("deploy/overlays/live/\n")
    # Inside a Git hook, GIT_DIR and GIT_INDEX_FILE point at the real repository:
    # without them gone, `git init` here would rewrite the real repository's config.
    clean = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t"]
    git += ["-c", "commit.gpgsign=false"]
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
        fake.write_text(body)
        fake.chmod(0o755)
    log = tmp_path / "calls.log"
    result = subprocess.run(
        ["/bin/bash", str(repo / "scripts/release/deploy.sh"), *args],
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
    written = repo / "deploy/overlays/live/kustomization.yaml"
    return Deployed(
        result,
        [
            re.sub(r"--metadata-file \S+", "--metadata-file F", call.replace(tag, "TAG"))
            for call in calls
        ],
        written.read_text().replace(tag, "TAG") if written.exists() else None,
    )


def collector_section(calls: list[str]) -> int:
    """Where the full deploy's collector step starts: its look at the Deployment already there."""
    return next(number for number, call in enumerate(calls) if " get deployment collector " in call)


def test_a_full_deploy_builds_migrates_and_rolls_out_the_collector(
    tmp_path: pathlib.Path,
) -> None:
    result, calls, overlay = deploy(tmp_path)

    assert result.returncode == 0, result.stderr
    assert any(call.startswith("docker buildx build") for call in calls)
    # The overlay it wrote names this build's exact image and the Job of this commit,
    # and that whole file is what kubeconform was given.
    assert overlay is not None
    assert f"digest: sha256:{1:064d}" in overlay
    assert "newName: fake-image_repository/light" in overlay
    assert "value: migrate-TAG" in overlay
    assert f"kubeconform -strict -summary - <<< {len(overlay.splitlines())} lines" in calls
    migrate = calls.index(
        "kubectl --context fake-context apply -k deploy/overlays/live -l velib/step=migrate"
    )
    collector = collector_section(calls)
    assert migrate < collector
    assert calls[collector:] == [
        "kubectl --context fake-context -n velib get deployment collector --ignore-not-found -o name",
        "kubectl --context fake-context apply -k deploy/overlays/live -l velib/step=run --dry-run=server",
        "kubectl --context fake-context diff -k deploy/overlays/live -l velib/step=run",
        "kubectl --context fake-context apply -k deploy/overlays/live -l velib/step=run",
        "kubectl --context fake-context -n velib rollout status deployment/collector --timeout=900s",
        "kubectl --context fake-context -n velib get pods -l app.kubernetes.io/name=collector -o wide",
    ]


def test_skip_collector_does_exactly_what_a_full_deploy_does_up_to_the_collector(
    tmp_path: pathlib.Path,
) -> None:
    full = deploy(tmp_path / "full")
    skipped = deploy(tmp_path / "skip", "--skip-collector")

    assert full.result.returncode == 0, full.result.stderr
    assert skipped.result.returncode == 0, skipped.result.stderr
    # The same overlay (image, digest, Job name, settings) and the same build, check,
    # setup, old-job delete, migrate and wait, in the same order; then nothing: no
    # restart, scale, apply or wait that could touch a collector.
    assert skipped.overlay == full.overlay
    assert skipped.calls == full.calls[: collector_section(full.calls)]
    assert "Collector left as it is" in skipped.result.stdout


def test_skip_collector_still_fails_when_the_migration_fails(tmp_path: pathlib.Path) -> None:
    result, calls, _ = deploy(tmp_path, "--skip-collector", FAKE_JOB="Failed")

    assert result.returncode == 1
    assert calls[-1].startswith("kubectl --context fake-context -n velib logs job/migrate-TAG")
    assert not any("velib/step=run" in call for call in calls)


def test_an_unknown_or_empty_argument_changes_nothing(tmp_path: pathlib.Path) -> None:
    for number, args in enumerate((["--skip-colector"], [""], ["--skip-collector", "x"])):
        result, calls, overlay = deploy(tmp_path / str(number), *args)

        assert result.returncode == 2, args
        assert calls == [], args
        assert overlay is None, args
