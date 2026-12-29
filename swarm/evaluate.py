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
from .providers import Request, make_provider
from .roles import develop_prompt
from .store import Store

DONE = ("approved", "needs_human")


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
        commit = repo.git(path, "commit-tree", repo.git(tree, "write-tree"), "-m", case.name)
        repo.git(path, "worktree", "remove", "--force", str(tree))
    repo.git(path, "branch", "-f", f"eval/{case.name}", commit)
    return commit


async def single_agent(settings: Settings, name: str, description: str, base: str) -> dict:
    config, started = worker_config("developer"), time.monotonic()
    provider = make_provider(config["provider"], config["auth"])
    checks, budget = load_config()["checks"]["commands"], load_config()["budget"]
    tree = repo.add_worktree(settings, f"single-{name}-{uuid.uuid4().hex[:6]}", base)
    feedback, cost, passed = "", None, False
    for revision in range(settings.max_revisions + 1):
        prompt = develop_prompt(description, "", feedback, "")
        usage = await provider.run(
            Request("developer", prompt, tree, config["auth"], revision,
                    timeout=budget["job_timeout_seconds"],
                    max_cost_usd=budget["max_task_cost_usd"])
        )
        cost = usage.cost_usd if cost is None else cost + (usage.cost_usd or 0)
        passed, feedback = await asyncio.to_thread(repo.run_checks, tree, checks)
        if passed:
            break
    return {"accepted": passed, "seconds": time.monotonic() - started, "cost": cost}


async def swarm(settings: Settings, description: str, base: str, timeout: float) -> dict:
    store, task_id, started = Store(settings), f"eval-{uuid.uuid4().hex[:8]}", time.monotonic()
    await store.submit(task_id, description, base, first_stage())
    status = ""
    while status not in DONE and time.monotonic() - started < timeout:
        await asyncio.sleep(0.5)
        status = (await store.task(task_id)).get("status")
    cost = (await store.task(task_id)).get("cost")
    return {
        "accepted": status == "approved",
        "seconds": time.monotonic() - started,
        "cost": float(cost) if cost else None,
    }


def summarise(rows: list[dict]) -> dict:
    costs = [r["cost"] for r in rows if r["cost"] is not None]
    return {
        "accepted": f"{sum(r['accepted'] for r in rows)}/{len(rows)}",
        "median_seconds": round(statistics.median(r["seconds"] for r in rows), 1),
        "cost_usd": round(sum(costs), 4) if costs else "unknown",
    }


async def run(settings: Settings, mode: str, timeout: float = 1800) -> dict:
    results: dict[str, list] = {}
    cases = sorted(p for p in (ROOT / "evals").iterdir() if (p / "task.md").is_file())
    for case in cases:
        description = (case / "task.md").read_text().strip()
        base = case_commit(settings, case)
        if mode in ("single", "both"):
            results.setdefault("single_agent", []).append(
                await single_agent(settings, case.name, description, base)
            )
        if mode in ("swarm", "both"):
            results.setdefault("swarm", []).append(await swarm(settings, description, base, timeout))
    return {name: summarise(rows) for name, rows in results.items()}
