"""Creating a task: pick the repository, check connections, queue it."""

import asyncio
import uuid
from pathlib import Path

from . import forge, preflight, repo
from .config import Settings, load_config, reload_dotenv
from .roles import kind_of, stage_of
from .store import Store

SAMPLE = "sample"


def repositories() -> dict[str, dict]:
    """The sample project plus [repositories.*] from swarm.toml."""
    return {SAMPLE: {}} | load_config().get("repositories", {})


def lookup(name: str) -> dict:
    """One repository entry: {} (sample), {path} or {forge, project}."""
    known = repositories()
    if name not in known:
        raise ValueError(
            f"unknown repository {name!r}; add [repositories.{name}] "
            "to swarm.toml"
        )
    entry = known[name]
    complete = "path" in entry or {"forge", "project"} <= entry.keys()
    if name != SAMPLE and not complete:
        raise ValueError(
            f"repository {name!r} needs either 'path', or 'forge' and 'project'"
        )
    if "forge" in entry and entry["forge"] not in forge.FORGES:
        raise ValueError(
            f"repository {name!r}: unknown forge {entry['forge']!r}"
        )
    return entry


def source_of(entry: dict) -> str:
    return str(Path(entry["path"]).expanduser().resolve())


def directory(entry: dict) -> str:
    """The name of a repository's working clone; '' is the sample's."""
    if "path" in entry:
        return repo.slug("local", source_of(entry))
    if entry:
        return repo.slug(entry.get("forge", ""), entry.get("project", ""))
    return ""


def checkout(settings: Settings, name: str) -> tuple[str, str]:
    """Make the repository ready. Returns (base commit, clone name)."""
    entry = lookup(name)
    if not entry:
        return repo.ensure_sample_repo(settings), ""

    def clone(path: Path) -> None:
        if "path" in entry:  # only committed work is copied
            source = source_of(entry)
            repo.git(path.parent, "clone", "-q", source, str(path))
        else:
            forge.FORGES[entry["forge"]]().clone(entry["project"], path)

    target = directory(entry)
    return forge.prepare(settings, target, clone), target


class ChecksFailed(RuntimeError):
    def __init__(self, checks: list[dict]):
        super().__init__("connection checks failed")
        self.checks = checks


async def check(settings: Settings, name: str) -> list[dict]:
    reload_dotenv()
    entry = lookup(name)
    return await asyncio.to_thread(preflight.run, settings, entry)


def check_can_start(role: str) -> None:
    workers = load_config()["workers"]
    if role not in workers or kind_of(role, workers[role]) != "edit":
        raise ValueError(f"{role!r} is not a role that can start a task")


async def create(
    settings: Settings,
    description: str,
    name: str = SAMPLE,
    checks: bool = True,
    role: str = "",
) -> tuple[str, list[dict]]:
    """Queue a task once everything it needs answers.

    Returns the task id and the check results. A role chosen by a person
    starts the task instead of triage.
    """
    description = description.strip()
    if not description:
        raise ValueError("describe the task")
    if role:
        check_can_start(role)
    results = await check(settings, name) if checks else []
    if any(r["status"] == "fail" for r in results):
        raise ChecksFailed(results)
    base, project = await asyncio.to_thread(checkout, settings, name)
    known = {
        "repository": name,
        "project": project,
        # Lets `publish` verify the target.
        "source": lookup(name).get("project", ""),
        "editor": role,
    }
    extra = {key: value for key, value in known.items() if value}
    task_id = f"task-{uuid.uuid4().hex[:8]}"
    stage = stage_of(role) if role else forge.first_stage()
    await Store(settings).submit(task_id, description, base, stage, **extra)
    return task_id, results
