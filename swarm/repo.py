"""Git worktrees: one per task, stage and revision."""

import os
import shutil
import subprocess
from pathlib import Path

from .config import ROOT, Settings

SAFE_ENV_NAMES = ("PATH", "HOME", "LANG", "TMPDIR")


def clean_env() -> dict[str, str]:
    """Environment for subprocesses that run repository code: no provider keys."""
    env = {name: os.environ[name] for name in SAFE_ENV_NAMES if name in os.environ}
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


def repo_path(settings: Settings) -> Path:
    return settings.home / "repos" / settings.prefix


def ensure_sample_repo(settings: Settings) -> str:
    """Copy the sample project into its own repository and return the base commit."""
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
    return git(path, "rev-parse", "main")


def add_worktree(settings: Settings, name: str, commit: str) -> Path:
    repo = repo_path(settings)
    path = settings.home / "worktrees" / settings.prefix / name
    # A worker stopped mid-job can leave a locked or half-created worktree.
    if path.exists():
        git(repo, "worktree", "remove", "--force", "--force", str(path))
    git(repo, "worktree", "prune")
    git(repo, "worktree", "add", "-q", "--detach", str(path), commit)
    return path
