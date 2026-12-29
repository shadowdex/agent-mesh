"""Compare the swarm with a single agent on the same tasks."""

import asyncio
import statistics
import tempfile
import time
import uuid
from pathlib import Path

from . import repo
from .config import ROOT, Settings, load_config, worker_config
from .forge import first_stage
from .prompts import develop_prompt
from .providers import AgentError, RateLimited, Request, Usage, make_provider
from .runs import OVER
from .store import Store


def case_commit(settings: Settings, case: Path) -> str:
    """A commit holding just this case's files, in the project repository."""
    repo.ensure_sample_repo(settings)
    path = repo.repo_path(settings)
    with tempfile.TemporaryDirectory() as scratch:
        tree = Path(scratch) / "case"
        repo.git(path, "worktree", "add", "-q", "--detach", str(tree))
        repo.git(tree, "rm", "-r", "-q", ".")
        for source in case.iterdir():
            if source.is_file() and source.name != "task.md":
                (tree / source.name).write_bytes(source.read_bytes())
        repo.git(tree, "add", "-A")
        written = repo.git(tree, "write-tree")
        commit = repo.git(path, "commit-tree", written, "-m", case.name)
        repo.git(path, "worktree", "remove", "--force", str(tree))
    repo.git(path, "branch", "-f", f"eval/{case.name}", commit)
    return commit


async def one_try(request: Request) -> tuple[bool, str, Usage]:
    """Run the model once, then the checks. Returns passed, output, usage."""
    provider = make_provider(
        worker_config("developer")["provider"], request.auth
    )
    try:
        usage = await provider.run(request)
    except (AgentError, RateLimited) as error:
        return False, str(error), error.usage
    commands = load_config()["checks"]["commands"]
    checks = await asyncio.to_thread(repo.run_checks, request.tree, commands)
    return *checks, usage


async def single_agent(
    settings: Settings, name: str, description: str, base: str
) -> dict:
    config, budget = worker_config("developer"), load_config()["budget"]
    name = f"single-{name}-{uuid.uuid4().hex[:6]}"
    tree = repo.add_worktree(settings, name, base)
    started, costs = time.monotonic(), []
    feedback, passed = "", False
    for revision in range(settings.max_revisions + 1):
        left = budget["max_task_cost_usd"] - sum(costs)
        if left <= 0:
            break
        request = Request(
            role="developer",
            prompt=develop_prompt(description, "", feedback, ""),
            tree=tree,
            auth=config["auth"],
            revision=revision,
            timeout=budget["job_timeout_seconds"],
            max_cost_usd=left,
            model=config.get("model", ""),
        )
        passed, feedback, usage = await one_try(request)
        if usage.cost_usd is not None:
            costs.append(usage.cost_usd)
        if passed:
            break
    return {
        "accepted": passed,
        "seconds": time.monotonic() - started,
        "cost": sum(costs) if costs else None,
    }


async def swarm(
    settings: Settings, description: str, base: str, timeout: float
) -> dict:
    store, task_id = Store(settings), f"eval-{uuid.uuid4().hex[:8]}"
    started = time.monotonic()
    await store.submit(task_id, description, base, first_stage())
    task = {}
    while task.get("status") not in OVER:
        if time.monotonic() - started > timeout:
            break
        await asyncio.sleep(0.5)
        task = await store.task(task_id)
    return {
        "accepted": task.get("status") == "approved",
        "seconds": time.monotonic() - started,
        "cost": float(task["cost"]) if task.get("cost") else None,
    }


def summarise(rows: list[dict]) -> dict:
    costs = [r["cost"] for r in rows if r["cost"] is not None]
    seconds = statistics.median(r["seconds"] for r in rows)
    return {
        "accepted": f"{sum(r['accepted'] for r in rows)}/{len(rows)}",
        "median_seconds": round(seconds, 1),
        "cost_usd": round(sum(costs), 4) if costs else "unknown",
    }


async def run(settings: Settings, mode: str, timeout: float = 1800) -> dict:
    results: dict[str, list] = {}
    folders = sorted((ROOT / "evals").iterdir())
    for case in (f for f in folders if (f / "task.md").is_file()):
        task = (case / "task.md").read_text().strip()
        base = case_commit(settings, case)
        if mode in ("single", "both"):
            row = await single_agent(settings, case.name, task, base)
            results.setdefault("single_agent", []).append(row)
        if mode in ("swarm", "both"):
            row = await swarm(settings, task, base, timeout)
            results.setdefault("swarm", []).append(row)
    return {name: summarise(rows) for name, rows in results.items()}
