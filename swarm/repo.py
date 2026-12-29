"""Git worktrees (one per task, stage and revision), checks and artifacts."""

import hashlib
import os
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

from .config import ROOT, SAFE_ENV, Settings


def clean_env() -> dict[str, str]:
    """Environment for subprocesses that run repository code: no credentials."""
    env = {name: os.environ[name] for name in SAFE_ENV if name in os.environ}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def git(cwd: Path, *args: str) -> str:
    command = [
        "git",
        "-c", "user.name=swarm",
        "-c", "user.email=swarm@localhost",
        "-c", "commit.gpgsign=false",
        "-c", "core.hooksPath=/dev/null",
        *args,
    ]  # fmt: skip
    done = subprocess.run(command, cwd=cwd, env=clean_env(), capture_output=True, text=True, check=False)
    if done.returncode:
        raise RuntimeError(f"git {args[0]} failed: {done.stderr.strip()}")
    return done.stdout.strip()


def repo_path(settings: Settings, project: str = "") -> Path:
    """The working clone for a project; without one, the sample project."""
    if not project:
        return settings.home / "repos" / settings.prefix
    if not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*", project):
        raise ValueError(f"bad project name {project!r}")
    return settings.home / "projects" / settings.prefix / project


def slug(kind: str, source: str) -> str:
    """A directory name for a project, unique per source."""
    digest = hashlib.sha256(f"{kind}:{source}".encode()).hexdigest()[:8]
    name = re.sub(r"[^A-Za-z0-9_-]+", "-", source.rstrip("/").split("/")[-1]) or "project"
    return f"{kind}-{name}-{digest}"


def ensure_sample_repo(settings: Settings) -> str:
    """Return the base commit, creating the sample project if there is no repository."""
    path = repo_path(settings)
    if not (path / ".git").exists():
        shutil.copytree(
            ROOT / "examples" / "invoice-repo",
            path,
            ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache", ".ruff_cache"),
            dirs_exist_ok=True,
        )
        git(path, "init", "-q", "-b", "main")
        git(path, "add", ".")
        git(path, "commit", "-q", "-m", "Sample invoice project")
    return git(path, "rev-parse", "HEAD")


def add_worktree(settings: Settings, name: str, commit: str, project: str = "") -> Path:
    repo = repo_path(settings, project)
    path = settings.home / "worktrees" / settings.prefix / name
    # A worker stopped mid-job can leave a locked or half-created worktree.
    if path.exists():
        git(repo, "worktree", "remove", "--force", "--force", str(path))
    git(repo, "worktree", "prune")
    git(repo, "worktree", "add", "-q", "--detach", str(path), commit)
    return path


def save_artifact(settings: Settings, task_id: str, name: str, text: str) -> str:
    path = settings.home / "artifacts" / settings.prefix / task_id / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return str(path.relative_to(settings.home))


def requirements_of(tree: Path) -> list[str]:
    """Arguments for `uv pip install` that bring in the target's dependencies."""
    if (tree / "requirements.txt").is_file():
        return ["-r", "requirements.txt"]
    if (tree / "pyproject.toml").is_file():
        project = tomllib.loads((tree / "pyproject.toml").read_text()).get("project", {})
        return project.get("dependencies", [])
    return []


def check_python(tree: Path, timeout: float) -> str:
    """A per-task virtual environment when the target has dependencies.

    Installing them runs third-party code: use the worker containers for any
    repository you do not trust.
    """
    wanted = requirements_of(tree)
    if not wanted:
        return sys.executable
    venv = tree.parent / f"{tree.name}.venv"
    python = venv / "bin" / "python"
    for command in (
        ["uv", "venv", "-q", "--clear", str(venv)],
        ["uv", "pip", "install", "-q", "--python", str(python), "pytest", "ruff", *wanted],
    ):
        subprocess.run(command, cwd=tree, env=clean_env(), capture_output=True, timeout=timeout, check=True)
    return str(python)


def run_checks(tree: Path, commands: list[list[str]], timeout: float = 300) -> tuple[bool, str]:
    output = []
    try:
        python = check_python(tree, timeout)
        for command in commands:
            done = subprocess.run(
                [python, "-m", *command],
                cwd=tree,
                env=clean_env(),
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
            output.append(done.stdout[-1500:] + done.stderr[-500:])
            if done.returncode:
                return False, "\n".join(output)
    except subprocess.TimeoutExpired:
        return False, "checks timed out"
    except subprocess.CalledProcessError as error:
        return False, f"could not install dependencies: {error.stderr[-800:]!r}"
    return True, "\n".join(output)
