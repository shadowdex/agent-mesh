"""What the dashboard reads from the working clones and artifacts."""

from pathlib import Path

from . import repo, tasks
from .config import Settings

LONGEST_DIFF = 30000
LONGEST_ARTIFACT = 8000


def branch_of(settings: Settings, project: str) -> str:
    """The branch tasks start from, or '' before the first clone."""
    path = repo.repo_path(settings, project)
    if not (path / ".git").exists():
        return "" if project else "main"
    # The clone's own HEAD never moves; tasks start from its origin's.
    head = "origin/HEAD" if project else "HEAD"
    try:
        name = repo.git(path, "rev-parse", "--abbrev-ref", head)
    except RuntimeError:
        return ""
    return name.removeprefix("origin/")


def repository_list(settings: Settings) -> list[dict]:
    return [
        {"name": name, "branch": branch_of(settings, tasks.directory(entry))}
        for name, entry in tasks.repositories().items()
    ]


def artifacts(settings: Settings, task_id: str) -> list[dict]:
    folder = settings.home / "artifacts" / settings.prefix / task_id
    if not folder.is_dir():
        return []

    def text(path: Path) -> str:
        return path.read_text(errors="replace")[-LONGEST_ARTIFACT:]

    return [{"name": p.name, "text": text(p)} for p in sorted(folder.iterdir())]


def diff(settings: Settings, project: str, base: str, commit: str) -> str:
    """The whole patch, as the reviewers saw it."""
    if not commit:
        return ""
    command = ["diff", "--no-color", "--no-ext-diff", "--stat", "--patch"]
    try:
        clone = repo.repo_path(settings, project)
        return repo.git(clone, *command, base, commit, "--")[:LONGEST_DIFF]
    except (RuntimeError, OSError, ValueError):
        return ""  # the clone was removed


def task_files(settings: Settings, task_id: str, data: dict) -> dict:
    project, commit = data.get("project", ""), data.get("commit", "")
    return {
        "branch": branch_of(settings, project),
        "artifacts": artifacts(settings, task_id),
        "diff": diff(settings, project, data.get("base", ""), commit),
    }


def count_worktrees(settings: Settings) -> int:
    folder = settings.home / "worktrees" / settings.prefix
    if not folder.is_dir():
        return 0
    trees = (p for p in folder.iterdir() if p.suffix != ".venv")
    return sum(1 for path in trees if path.is_dir())
