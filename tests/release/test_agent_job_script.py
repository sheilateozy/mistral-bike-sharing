"""scripts/release/agent_job.sh: both CronJobs on this commit's image, and always paused."""

import os
import pathlib
import shutil
import subprocess

import pytest
import yaml

REPO = pathlib.Path(__file__).resolve().parents[2]
DIGEST = f"sha256:{1:064d}"
RELEASE = f"""images:
  - name: velib-light
    newName: registry/light
    digest: {DIGEST}
patches:
      - op: replace
        path: /metadata/name
        value: migrate-TAG
"""
FAKES = {
    "terraform": 'echo "fake-${!#}"',
    "gcloud": 'if [[ "$*" == *"info --format"* ]]; then echo /nowhere; fi',
    "kubeconform": "cat >/dev/null",
    "kubectl": """echo "kubectl $*" >>"$FAKE_LOG"
case " $* " in
  *" config current-context "*) echo ctx ;;
  *" get deployment collector "*) echo collector-config-abc ;;
  *" get cronjob agent-job "*) echo "$FAKE_PAUSED" ;;
esac""",
}


def release(
    tmp_path: pathlib.Path, *, tag: str | None = None, paused: str = "true"
) -> tuple[subprocess.CompletedProcess[str], list[str], pathlib.Path]:
    """Run the script in a clean copy of the repo, with fake cloud tools.

    `tag` is the commit the release overlay was written for, this one unless given. Gives
    the result, the calls to the cluster and the overlay's path.
    """
    repo = tmp_path / "repo"
    (repo / "scripts/release").mkdir(parents=True)
    shutil.copy(REPO / "scripts/release/agent_job.sh", repo / "scripts/release/agent_job.sh")
    (repo / ".gitignore").write_text("deploy/overlays/live*/\n")
    # Inside a Git hook, GIT_DIR points at the real repository.
    clean = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t"]
    git += ["-c", "commit.gpgsign=false"]
    for command in (["init", "-q"], ["add", "-A"], ["commit", "-q", "--no-verify", "-m", "x"]):
        subprocess.run([*git, *command], check=True, env=clean)
    head = subprocess.check_output([*git, "rev-parse", "--short", "HEAD"], text=True, env=clean)
    (repo / "deploy/overlays/live").mkdir(parents=True)
    (repo / "deploy/overlays/live/kustomization.yaml").write_text(
        RELEASE.replace("TAG", tag or head.strip())
    )
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in FAKES.items():
        (bin_dir / name).write_text(f"#!/usr/bin/env bash\n{body}\n")
        (bin_dir / name).chmod(0o755)
    log = tmp_path / "calls.log"
    log.touch()
    result = subprocess.run(
        ["/bin/bash", str(repo / "scripts/release/agent_job.sh")],
        capture_output=True,
        text=True,
        check=False,
        env={
            "PATH": f"{bin_dir}:/usr/bin:/bin",
            "HOME": str(tmp_path),
            "FAKE_LOG": str(log),
            "FAKE_PAUSED": paused,
        },
    )
    overlay = repo / "deploy/overlays/live-agent-job/kustomization.yaml"
    return result, log.read_text().splitlines(), overlay


def test_both_cronjobs_get_this_commits_image_and_the_hourly_one_is_paused(
    tmp_path: pathlib.Path,
) -> None:
    result, calls, overlay = release(tmp_path)

    assert result.returncode == 0, result.stderr
    written = yaml.safe_load(overlay.read_text())
    (image,) = written["images"]
    assert (image["newName"], image["digest"]) == ("registry/light", DIGEST)
    paused, *patches = [yaml.safe_load(patch["patch"]) for patch in written["patches"]]
    assert (paused["metadata"]["name"], paused["spec"]) == ("agent-job", {"suspend": True})

    # Each patch names a CronJob, its containers and their settings as the repo has them:
    # a wrong name would add an empty container instead.
    files = [
        yaml.safe_load((REPO / f"deploy/agent-job/{name}.yaml").read_text())
        for name in ("cronjob", "final-scores")
    ]
    assert len(patches) == len(files)
    for patch, real in zip(patches, files, strict=True):
        assert patch["metadata"]["name"] == real["metadata"]["name"]
        mine, theirs = (
            one["spec"]["jobTemplate"]["spec"]["template"]["spec"] for one in (patch, real)
        )
        for kind in ("initContainers", "containers"):
            (changed,), (container,) = mine[kind], theirs[kind]
            assert changed["name"] == container["name"]
            names = {variable["name"] for variable in container["env"]}
            assert {variable["name"] for variable in changed["env"]} <= names

    # Checked by the cluster, compared, then applied.
    steps = [call for call in calls if " -k " in call and "kustomize" not in call]
    on = "kubectl --context ctx -n velib"
    folder = "-k deploy/overlays/live-agent-job"
    assert steps == [
        f"{on} apply {folder} --dry-run=server",
        f"{on} diff {folder}",
        f"{on} apply {folder}",
    ]


def test_another_commits_image_is_refused_before_the_cluster_is_touched(
    tmp_path: pathlib.Path,
) -> None:
    result, calls, _ = release(tmp_path, tag="0000000")

    assert result.returncode == 1
    assert "deploy.sh --skip-collector" in result.stderr
    assert calls == []


@pytest.mark.parametrize("paused", ["false", ""])
def test_a_job_that_ends_up_running_is_an_error(tmp_path: pathlib.Path, paused: str) -> None:
    result, _, _ = release(tmp_path, paused=paused)

    assert result.returncode == 1
    assert "isn't paused" in result.stderr
