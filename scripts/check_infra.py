"""Commit checks for Terraform, Kubernetes, Dockerfiles, shell scripts and GitHub workflows.

Usage, from the repo root: python3 scripts/check_infra.py COMMAND [FILE...]

Commands:
  init        set up each Terraform folder (terraform init -backend=false) and tflint's plugins
  terraform   terraform validate on every root module
  tflint      tflint on every Terraform folder, with the repo's .tflint.hcl
  trivy       trivy config on Terraform and Dockerfiles; fails on HIGH or CRITICAL findings
  kubernetes  render each kustomization, then check it and every plain manifest with
              kubeconform -strict and trivy config
  reasons     every ignore comment in FILE... names a rule and ends with `# <why>`

It uses only the standard library, so it runs before any project environment exists.
The coding skill's setup_checks.py imports it too, to detect which checks a repo needs.
"""

import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterable
from pathlib import Path

INSTALL = {
    "terraform": "brew install hashicorp/tap/terraform",
    "tflint": "brew install --cask terraform-linters/tap/tflint",
    "trivy": "brew install trivy",
    "hadolint": "brew install hadolint",
    "kubeconform": "brew install kubeconform",
    "kubectl": "brew install kubectl",
    "actionlint": "brew install actionlint",
    "shellcheck": "brew install shellcheck",
    "shfmt": "brew install shfmt",
}
DOCKERFILE = re.compile(r"(^|/)(Dockerfile|Containerfile)(\.[^/]*)?$|\.[Dd]ockerfile$")
WORKFLOW = re.compile(r"^\.github/workflows/[^/]+\.ya?ml$")
KUSTOMIZATION = ("kustomization.yaml", "kustomization.yml", "Kustomization")
SHEBANG = re.compile(r"^#!.*\b(ba|da|k)?sh\b")
LOCAL_MODULE = re.compile(r'^\s*source\s*=\s*"(\.{1,2}/[^"]*)"', re.MULTILINE)
MANIFEST = re.compile(r"^apiVersion:", re.MULTILINE), re.compile(r"^kind:", re.MULTILINE)
SKIP_DIRS = ["**/.terraform", "**/node_modules", "**/.venv"]
TRIVY = [
    "config",
    "--quiet",
    "--disable-telemetry",
    "--table-mode",
    "detailed",
    "--severity",
    "HIGH,CRITICAL",
    "--exit-code",
    "1",
]
KUBECONFORM_SCHEMAS = [
    "default",
    # Custom resources, such as GKE's BackendConfig and cert-manager's Certificate.
    (
        "https://raw.githubusercontent.com/datreeio/CRDs-catalog/main/"
        "{{.Group}}/{{.ResourceKind}}_{{.ResourceAPIVersion}}.json"
    ),
]
# An ignore comment, then the rule IDs it turns off. Each must end with `# <why>`.
IGNORE = re.compile(
    r"(?:#|//)\s*(?:hadolint\s+ignore=|shellcheck\s+disable=|tflint-ignore(?:-file)?:|"
    r"trivy:ignore:|zizmor:\s*ignore\[)",
    re.IGNORECASE,
)
# The reason may start with a one-letter word ("# a base image pins it ...").
EXPLAINED = re.compile(IGNORE.pattern + r"\s*[\w.,\- \]]+?\s*(?:#|--)\s*.*?\w{2,}", re.IGNORECASE)


# --- Finding the files ---


def repo_files(root: Path) -> list[str]:
    """Every file Git tracks or would track (new files too, ignored ones not)."""
    git = need("git")
    listed = subprocess.run(
        [git, "ls-files", "--cached", "--others", "--exclude-standard"],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
    )
    return [name for name in listed.stdout.splitlines() if (root / name).is_file()]


def terraform_dirs(files: Iterable[str]) -> list[str]:
    """Folders holding .tf files, skipping the copies Terraform keeps under .terraform/."""
    return sorted(
        {
            Path(name).parent.as_posix()
            for name in files
            if name.endswith(".tf") and ".terraform" not in Path(name).parts
        }
    )


def terraform_roots(root: Path, files: Iterable[str]) -> list[str]:
    """Terraform folders that no other folder calls as a local module.

    `terraform validate` on a root module also checks every module it calls, so
    checking only the roots covers everything and needs one `terraform init` each.
    """
    folders = terraform_dirs(files)
    called = set()
    for folder in folders:
        for tf in (root / folder).glob("*.tf"):
            for source in LOCAL_MODULE.findall(tf.read_text(encoding="utf-8")):
                called.add(os.path.normpath(Path(folder, source)))
    return [folder for folder in folders if os.path.normpath(folder) not in called]


def uses_google(root: Path, files: Iterable[str]) -> bool:
    """True if any Terraform file uses the Google Cloud provider."""
    pattern = re.compile(r'hashicorp/google|provider\s+"google|resource\s+"google_')
    return any(
        pattern.search(tf.read_text(encoding="utf-8"))
        for folder in terraform_dirs(files)
        for tf in (root / folder).glob("*.tf")
    )


def kustomize_dirs(files: Iterable[str]) -> list[str]:
    """Folders with a kustomization file; their YAML is checked after rendering."""
    return sorted(
        {Path(name).parent.as_posix() for name in files if Path(name).name in KUSTOMIZATION}
    )


def is_manifest(root: Path, name: str) -> bool:
    """True for a YAML file that holds Kubernetes objects (apiVersion and kind)."""
    if not name.endswith((".yaml", ".yml")) or name.startswith(".github/"):
        return False
    text = (root / name).read_text(encoding="utf-8", errors="replace")
    return all(pattern.search(text) for pattern in MANIFEST)


def plain_manifests(root: Path, files: list[str]) -> list[str]:
    """Kubernetes manifests outside kustomize folders and Helm charts."""
    skip = [Path(folder) for folder in kustomize_dirs(files)]
    skip += [Path(name).parent for name in files if Path(name).name == "Chart.yaml"]
    return [
        name
        for name in files
        if is_manifest(root, name) and not any(folder in Path(name).parents for folder in skip)
    ]


def is_shell(root: Path, name: str) -> bool:
    """True for a .sh/.bash file, or a file without a suffix that starts with a shell shebang."""
    path = root / name
    if path.suffix in {".sh", ".bash"}:
        return True
    if path.suffix:
        return False
    with path.open("rb") as handle:
        return bool(SHEBANG.match(handle.readline().decode("utf-8", errors="replace")))


def detect(root: Path) -> set[str]:
    """Which kinds of infrastructure and script files the repo has."""
    files = repo_files(root)
    found = {
        "terraform": bool(terraform_dirs(files)),
        "docker": any(DOCKERFILE.search(name) for name in files),
        "kubernetes": bool(kustomize_dirs(files) or plain_manifests(root, files)),
        "actions": any(WORKFLOW.match(name) for name in files),
        "shell": any(is_shell(root, name) for name in files),
    }
    return {kind for kind, present in found.items() if present}


# --- Running the tools ---


def need(tool: str) -> str:
    """The tool's full path, or exit with the command that installs it."""
    path = shutil.which(tool)
    if path is None:
        sys.exit(f"{tool} is missing. Install it with: {INSTALL.get(tool, 'your package manager')}")
    return path


def run(command: list[str], cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    """Run a tool and capture its output, so it can be shown under a clear heading."""
    return subprocess.run(command, cwd=cwd, capture_output=True, text=True, check=False)


def report(failures: list[str]) -> None:
    """Print every failure and exit 1, or exit 0 if there were none."""
    if failures:
        sys.exit("\n\n".join(failures))


def init(root: Path) -> list[str]:
    """Make each Terraform root ready for `terraform validate`, and install tflint's plugins.

    Returns the folders it ran `terraform init` in; folders already set up are skipped.
    """
    files = repo_files(root)
    terraform = need("terraform")
    done = []
    for folder in terraform_roots(root, files):
        if (root / folder / ".terraform").is_dir():
            continue
        result = run(
            [terraform, f"-chdir={folder}", "init", "-backend=false", "-input=false", "-no-color"]
        )
        if result.returncode != 0:
            sys.exit(f"terraform init failed in {folder}:\n{result.stdout}{result.stderr}")
        done.append(folder)
    if terraform_dirs(files) and (root / ".tflint.hcl").is_file():
        config = str((root / ".tflint.hcl").resolve())
        result = run([need("tflint"), "--init", f"--config={config}"])
        if result.returncode != 0:
            sys.exit(f"tflint --init failed:\n{result.stdout}{result.stderr}")
    return done


def check_terraform(root: Path) -> None:
    """Run `terraform validate` on every root module."""
    terraform = need("terraform")
    failures = []
    for folder in terraform_roots(root, repo_files(root)):
        if not (root / folder / ".terraform").is_dir():
            # A fresh worktree has no .terraform folder. This init reads no state and
            # touches no backend; it only fetches providers, so it's safe to run here.
            init = run(
                [
                    terraform,
                    f"-chdir={folder}",
                    "init",
                    "-backend=false",
                    "-input=false",
                    "-no-color",
                ]
            )
            if init.returncode != 0:
                failures.append(
                    f"Terraform in {folder} isn't set up yet, and init failed:\n"
                    f"{init.stdout}{init.stderr}\nRun: terraform -chdir={folder} init -backend=false "
                    "(or rerun setup_checks.py)"
                )
                continue
        result = run([terraform, f"-chdir={folder}", "validate", "-no-color"])
        if result.returncode != 0:
            hint = ""
            if "terraform init" in result.stdout + result.stderr:
                hint = f"\nRun: terraform -chdir={folder} init -backend=false, then commit again."
            failures.append(
                f"terraform validate in {folder}:\n{result.stdout}{result.stderr}{hint}"
            )
    report(failures)


def check_tflint(root: Path) -> None:
    """Run tflint on every Terraform folder with the repo's .tflint.hcl."""
    config = root / ".tflint.hcl"
    if not config.is_file():
        sys.exit("No .tflint.hcl at the repo root. Rerun setup_checks.py to add it.")
    command = [need("tflint"), "--recursive", f"--config={config.resolve()}", "--format=compact"]
    result = run([*command, "--no-color"], cwd=root)
    if result.returncode != 0:
        output = result.stdout + result.stderr
        if "tflint --init" in output:
            output += "\nRun: tflint --init --config=.tflint.hcl, then commit again."
        sys.exit(output)


def trivy(target: Path, root: Path, scanners: str) -> subprocess.CompletedProcess[str]:
    """Run `trivy config` on one folder, with the repo's .trivyignore.yaml if it has one.

    Trivy refreshes its checks once a day. With no internet it uses the checks
    built into the binary, so the check still runs offline.
    """
    command = [need("trivy"), *TRIVY, "--misconfig-scanners", scanners]
    for skip in SKIP_DIRS:
        command += ["--skip-dirs", skip]
    ignores = root / ".trivyignore.yaml"
    if ignores.is_file():
        command += ["--ignorefile", str(ignores.resolve())]
    return run([*command, str(target)], cwd=target)


def check_trivy(root: Path) -> None:
    """Scan Terraform and Dockerfiles for high-risk settings."""
    result = trivy(root, root, "terraform,dockerfile")
    if result.returncode != 0:
        sys.exit(f"trivy found high-risk settings:\n{result.stdout}{result.stderr}")


def kubeconform(manifests: list[Path], cache: Path) -> str:
    """Validate manifests against the Kubernetes API schemas; return the errors, if any."""
    command = [need("kubeconform"), "-strict", "-summary", "-cache", str(cache)]
    for location in KUBECONFORM_SCHEMAS:
        command += ["-schema-location", location]
    result = run([*command, *map(str, manifests)])
    if result.returncode == 0:
        return ""
    output = result.stdout + result.stderr
    if "failed downloading schema" in output:
        output += (
            "\nkubeconform needs the internet the first time it sees a kind of object, to "
            f"download its schema (then it's cached in {cache}). Connect and commit again."
        )
    return output


def check_kubernetes(root: Path) -> None:
    """Check rendered kustomizations and plain manifests with kubeconform and trivy.

    Kustomize patches are partial objects, so the checks run on the rendered output.
    Comments don't survive rendering: to ignore a trivy finding there, use an entry
    in .trivyignore.yaml whose path is `<folder>/kustomize-output.yaml`.
    """
    files = repo_files(root)
    cache = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "kubeconform"
    cache.mkdir(parents=True, exist_ok=True)
    failures = []
    with tempfile.TemporaryDirectory() as scratch:
        out = Path(scratch)
        folders = kustomize_dirs(files)
        kubectl = need("kubectl") if folders else ""
        for folder in folders:
            rendered = run([kubectl, "kustomize", folder], cwd=root)
            if rendered.returncode != 0:
                failures.append(f"kubectl kustomize {folder} failed:\n{rendered.stderr}")
                continue
            target = out / folder / "kustomize-output.yaml"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(rendered.stdout, encoding="utf-8")
        for name in plain_manifests(root, files):
            (out / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(root / name, out / name)
        checked = sorted(out.rglob("*.y*ml"))
        if checked and (errors := kubeconform(checked, cache)):
            failures.append(
                "kubeconform (Kubernetes API schemas). <folder>/kustomize-output.yaml is what "
                f"`kubectl kustomize <folder>` renders:\n{errors.replace(scratch + '/', '')}"
            )
        if checked:
            result = trivy(out, root, "kubernetes")
            if result.returncode != 0:
                failures.append(f"trivy found high-risk settings:\n{result.stdout}{result.stderr}")
    report(failures)


def check_reasons(names: list[str]) -> None:
    """Fail on any ignore comment that doesn't name its rule and end with `# <why>`."""
    problems = []
    for name in names:
        path = Path(name)
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        for number, line in enumerate(lines, start=1):
            if IGNORE.search(line) and not EXPLAINED.search(line):
                directive = line[line.index("#") if "#" in line else line.index("//") :].strip()
                problems.append(
                    f"{name}:{number}: `{directive}` turns a check off. Name the rule and end the "
                    f"line with why it's safe here: `{directive} # <why>`"
                )
        if path.name == ".trivyignore.yaml":
            problems += trivyignore_problems(name, lines)
    report(problems)


def trivyignore_problems(name: str, lines: list[str]) -> list[str]:
    """Each entry in .trivyignore.yaml needs a `statement` that says why."""
    problems = []
    entry = 0
    explained = True
    for number, line in enumerate([*lines, "- id: end"], start=1):
        if re.match(r"\s*-\s+id:", line):
            if entry and not explained:
                problems.append(f"{name}:{entry}: add `statement: <why this finding is safe>`")
            entry, explained = number, False
        elif re.match(r"\s*statement:\s*\S{2,}", line):
            explained = True
    return problems


def main() -> None:
    """Run the command named on the command line."""
    root = Path.cwd()
    commands = {
        "init": lambda: init(root),
        "terraform": lambda: check_terraform(root),
        "tflint": lambda: check_tflint(root),
        "trivy": lambda: check_trivy(root),
        "kubernetes": lambda: check_kubernetes(root),
        "reasons": lambda: check_reasons(sys.argv[2:]),
    }
    if len(sys.argv) < 2 or sys.argv[1] not in commands:
        sys.exit(__doc__)
    commands[sys.argv[1]]()


if __name__ == "__main__":
    main()
