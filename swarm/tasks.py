"""Creating a task: pick the repository, check connections, queue it."""

import asyncio
import uuid

from . import forge, preflight, repo
from .config import Settings, load_config
from .store import Store

SAMPLE = "sample"


def repositories() -> dict[str, dict]:
    """The sample project plus [repositories.*] from swarm.toml."""
    return {SAMPLE: {}} | load_config().get("repositories", {})


def lookup(name: str) -> dict:
    """One repository entry: {} (sample), {path} or {forge, project}."""
    known = repositories()
    if name not in known:
        raise ValueError(f"unknown repository {name!r}; add [repositories.{name}] to swarm.toml")
    entry = known[name]
    if name != SAMPLE and not ("path" in entry or {"forge", "project"} <= entry.keys()):
        raise ValueError(f"repository {name!r} needs either 'path', or 'forge' and 'project'")
    if "forge" in entry and entry["forge"] not in forge.FORGES:
        raise ValueError(f"repository {name!r}: unknown forge {entry['forge']!r}")
    return entry


def checkout(settings: Settings, name: str) -> tuple[str, str]:
    """Make the repository ready. Returns (base commit, clone directory name)."""
    entry = lookup(name)
    if not entry:
        return repo.ensure_sample_repo(settings), ""
    if "path" in entry:
        source = str(repo.Path(entry["path"]).expanduser().resolve())
        directory = repo.slug("local", source)
        # Only committed work is copied.
        clone = lambda path: repo.git(path.parent, "clone", "-q", source, str(path))
    else:
        client = forge.FORGES[entry["forge"]]()
        directory = repo.slug(entry["forge"], entry["project"])
        clone = lambda path: client.clone(entry["project"], path)
    return forge.prepare(settings, directory, clone), directory


class ChecksFailed(RuntimeError):
    def __init__(self, checks: list[dict]):
        super().__init__("connection checks failed")
        self.checks = checks


async def check(settings: Settings, name: str) -> list[dict]:
    entry = lookup(name)
    return await asyncio.to_thread(preflight.run, settings, entry)


async def create(
    settings: Settings, description: str, name: str = SAMPLE, checks: bool = True
) -> tuple[str, list[dict]]:
    """Queue a task once everything it needs answers. Returns (task id, check results)."""
    results = await check(settings, name) if checks else []
    if any(r["status"] == "fail" for r in results):
        raise ChecksFailed(results)
    base, directory = await asyncio.to_thread(checkout, settings, name)
    extra = {"repository": name}
    if directory:
        extra["project"] = directory
    if "project" in lookup(name):
        extra["source"] = lookup(name)["project"]  # lets `publish` verify the target
    task_id = f"task-{uuid.uuid4().hex[:8]}"
    await Store(settings).submit(task_id, description, base, forge.first_stage(), **extra)
    return task_id, results
