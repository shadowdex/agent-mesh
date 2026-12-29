"""Git worktrees (one per task, stage and revision), checks and artifacts."""

import hashlib
import os
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

from .config import ROOT, SAFE_ENV, Settings, own_env
from .processes import kill_group


def clean_env() -> dict[str, str]:
    """Environment for subprocesses that run repository code: no credentials."""
    env = {name: os.environ[name] for name in SAFE_ENV if name in os.environ}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def git(cwd: Path, *args: str, env: dict | None = None) -> str:
    command = [
        "git",
        "-c", "user.name=swarm",
        "-c", "user.email=swarm@localhost",
        "-c", "commit.gpgsign=false",
        "-c", "core.hooksPath=/dev/null",
        *args,
    ]  # fmt: skip
    # Repositories may hold text that is not UTF-8.
    done = subprocess.run(
        command,
        cwd=cwd,
        env=env or clean_env(),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        errors="replace",
        check=False,
    )
    if done.returncode:
        raise RuntimeError(f"git {args[0]} failed: {done.stderr.strip()}")
    return done.stdout.strip()


def remote_git(cwd: Path, *args: str) -> str:
    """To fetch and push, git needs your own login. It must not ask for one."""
    return git(cwd, *args, env={**own_env(), "GIT_TERMINAL_PROMPT": "0"})


def fence_tools(home: Path) -> None:
    """Stop ruff and pytest from picking up settings above the worktrees.

    Both search parent folders, where they would find this project's own.
    """
    home.mkdir(parents=True, exist_ok=True)
    for name in ("ruff.toml", "pytest.ini"):
        (home / name).touch()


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
    name = (
        re.sub(r"[^A-Za-z0-9_-]+", "-", source.rstrip("/").split("/")[-1])
        or "project"
    )
    return f"{kind}-{name}-{digest}"


def ensure_sample_repo(settings: Settings) -> str:
    """Return the sample project's commit, creating it on first use."""
    path = repo_path(settings)
    if not (path / ".git").exists():
        shutil.copytree(
            ROOT / "examples" / "invoice-repo",
            path,
            ignore=shutil.ignore_patterns(
                "__pycache__", ".pytest_cache", ".ruff_cache"
            ),
            dirs_exist_ok=True,
        )
        git(path, "init", "-q", "-b", "main")
        git(path, "add", ".")
        git(path, "commit", "-q", "-m", "Sample invoice project")
    return git(path, "rev-parse", "HEAD")


def add_worktree(
    settings: Settings, name: str, commit: str, project: str = ""
) -> Path:
    repo = repo_path(settings, project)
    path = settings.home / "worktrees" / settings.prefix / name
    fence_tools(settings.home)
    git(repo, "worktree", "prune")
    git(repo, "worktree", "add", "-q", "--detach", str(path), commit)
    return path


def save_artifact(
    settings: Settings, task_id: str, name: str, text: str
) -> None:
    folder = settings.home / "artifacts" / settings.prefix / task_id
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(text)


def requirements_of(tree: Path) -> list[str]:
    """Arguments for `uv pip install`: what the target depends on."""
    if (tree / "requirements.txt").is_file():
        return ["-r", "requirements.txt"]
    if (tree / "pyproject.toml").is_file():
        project = tomllib.loads((tree / "pyproject.toml").read_text()).get(
            "project", {}
        )
        return project.get("dependencies", [])
    return []


class CheckFailed(Exception):
    """The project's own fault, reported to whoever wrote the change."""


def execute(command: list[str], tree: Path, timeout: float) -> tuple[int, str]:
    """Run a program and everything it starts, for a limited time."""
    # Where the target keeps its own package, which is not installed.
    package = {"PYTHONPATH": str(tree / "src")}
    process = subprocess.Popen(
        command,
        cwd=tree,
        env=clean_env() | package,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        errors="replace",
        start_new_session=True,
    )
    try:
        out, err = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        raise CheckFailed("checks timed out") from None
    finally:
        # A server a test left behind would otherwise run on.
        kill_group(process.pid)
        process.wait()
    return process.returncode, out[-1500:] + err[-800:]


def check_python(tree: Path, timeout: float) -> str:
    """A virtual environment for the task when the target has dependencies.

    Installing them runs third-party code: use the worker containers for any
    repository you do not trust.
    """
    try:
        wanted = requirements_of(tree)
    except tomllib.TOMLDecodeError as error:
        raise CheckFailed(f"pyproject.toml is not valid: {error}") from None
    if not wanted:
        return sys.executable
    venv = tree.parent / f"{tree.name}.venv"
    python = str(venv / "bin" / "python")
    install = ["uv", "pip", "install", "-q", "--python", python]
    for command in (
        ["uv", "venv", "-q", "--clear", str(venv)],
        [*install, "pytest", "ruff", *wanted],
    ):
        code, output = execute(command, tree, timeout)
        if code:
            raise CheckFailed(f"could not install dependencies: {output}")
    return python


def run_checks(
    tree: Path, commands: list[list[str]], timeout: float = 300
) -> tuple[bool, str]:
    """Whether every check passed, and what they printed."""
    outputs = []
    try:
        python = check_python(tree, timeout)
        for command in commands:
            code, output = execute([python, "-m", *command], tree, timeout)
            outputs.append(output)
            if code:
                return False, "\n".join(outputs)
    except CheckFailed as failed:
        return False, "\n".join([*outputs, str(failed)])
    return True, "\n".join(outputs)
