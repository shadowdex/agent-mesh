"""Everything the dashboard shows, read in one go."""

import asyncio
import json
import time

from . import disk
from .config import Settings, load_config
from .resources import resource_rows
from .roles import all_stages, kind_of, stage_of
from .runs import (
    count_statuses,
    current_stage,
    run_steps,
    run_times,
    who_worked,
)
from .store import Store, group_of

NAMES = [
    "Ada", "Bix", "Cleo", "Dot", "Echo", "Fern", "Gus", "Hopper",
    "Iris", "Juno", "Kit", "Lumo", "Mika", "Nova", "Otto", "Pip",
    "Quill", "Remy", "Sol", "Tess", "Umi", "Vega", "Wren", "Zed",
]  # fmt: skip
LISTED_TASKS = 100
LISTED_EVENTS = 100
MEMORY_FIELDS = ("name", "version", "kind", "value", "source")


def dollars(cost: str | None, unknown: str = "") -> str:
    return f"${float(cost):.3f}" if cost else unknown


def title_of(description: str) -> str:
    return (description.strip().splitlines() or [""])[0][:120]


def task_of_entry(fields: dict) -> str:
    try:
        return json.loads(fields.get("job", "{}")).get("task_id", "")
    except (ValueError, AttributeError):
        return ""


def age(entry_id: str) -> float:
    """Seconds since a stream entry was added."""
    return round(time.time() - int(entry_id.split("-")[0]) / 1000, 1)


def role_rows(workers: dict) -> list[dict]:
    return [
        {"name": role, "kind": kind_of(role, c), "stage": stage_of(role)}
        for role, c in workers.items()
    ]


class Snapshot:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.store = Store(settings)
        self.redis = self.store.redis
        self.previous: dict = {}  # the last CPU reading of the Redis server

    async def state(self) -> dict:
        config = load_config()
        workers = config["workers"]
        usage, server = await self.usage(), await self.server()
        worktrees = await asyncio.to_thread(disk.count_worktrees, self.settings)
        tasks, counts = await self.tasks(workers)
        supervisor = await self.redis.hgetall(self.store.key("supervisor"))
        return {
            "now": time.time(),
            "redis": [server],
            "limits": [supervisor] if supervisor else [],
            "capacity": config["limits"]["max_workers"],
            "agents": await self.agents(),
            "roles": role_rows(workers),
            "queues": await self.queues(workers),
            "tasks": tasks,
            "counts": counts,
            "resources": resource_rows(config, usage, server, worktrees),
            "usage": usage,
            "memory": await self.memory(),
            "activity": await self.activity(),
        }

    async def detail(self, task_id: str) -> dict | None:
        """One task with its history, check output, artifacts and diff."""
        if not await self.redis.sismember(self.store.key("tasks"), task_id):
            return None
        data = await self.store.task(task_id)
        result = json.loads(data.get("result", "{}"))
        history = await self.store.history(task_id)
        for event in history:
            event["name"] = await self.nickname(event.get("agent", ""))
        return {
            **await self.task_row(task_id, load_config()["workers"]),
            "description": data.get("description", ""),
            "acceptance": data.get("acceptance", ""),
            "feedback": data.get("feedback", ""),
            "commit_full": data.get("commit", ""),
            "source": data.get("source", ""),
            # Clones are named after their forge: see repo.slug.
            "forge": data.get("project", "").partition("-")[0],
            "passed": result.get("passed"),
            "result": result.get("detail", ""),
            "history": history,
            **await asyncio.to_thread(
                disk.task_files, self.settings, task_id, data
            ),
        }

    # ---- agents

    async def nickname(self, agent_id: str) -> str:
        """Given out once and kept, so a departed agent still has a name."""
        if not agent_id:
            return ""
        key = self.store.key("nicknames")
        if name := await self.redis.hget(key, agent_id):
            return name
        count = await self.redis.incr(self.store.key("nicknames", "count"))
        again, index = divmod(count - 1, len(NAMES))
        name = NAMES[index] + (f" {again + 1}" if again else "")
        await self.redis.hsetnx(key, agent_id, name)
        return await self.redis.hget(key, agent_id)

    async def person(self, agent_id: str) -> str:
        if not agent_id:
            return ""
        name = await self.nickname(agent_id)
        alive = await self.store.is_alive(agent_id)
        return name if alive else f"{name} (stopped)"

    async def agents(self) -> list[dict]:
        rows = []
        registered = self.store.key("agents")
        for agent_id in sorted(await self.redis.smembers(registered)):
            data = await self.redis.hgetall(self.store.key("agent", agent_id))
            if not data:  # its registration expired
                await self.redis.srem(registered, agent_id)
                continue
            data.pop("job", None)
            alive = await self.store.is_alive(agent_id)
            if not alive:
                data["task"] = ""  # the queues show who holds it now
            rows.append(
                {
                    "name": await self.nickname(agent_id),
                    **data,
                    "status": "alive" if alive else "lost",
                    "id": agent_id,
                }
            )
        return rows

    # ---- queues

    async def queues(self, workers: dict) -> list[dict]:
        rows = []
        for stage in all_stages(workers):
            stream = self.store.stream(stage)
            if not await self.redis.exists(stream):
                continue
            for group in await self.redis.xinfo_groups(stream):
                if group["name"] == group_of(stage):
                    rows.append(await self.queue_row(stage, stream, group))
        later = await self.redis.zcard(self.store.key("tasks", "scheduled"))
        dead = await self.redis.xlen(self.store.key("tasks", "dead"))
        rows.append({"queue": "scheduled", "waiting": later})
        rows.append({"queue": "dead", "waiting": dead})
        return rows

    async def queue_row(self, stage: str, stream: str, group: dict) -> dict:
        name = group["name"]
        oldest = await self.redis.xpending_range(
            stream, name, min="-", max="+", count=1
        )
        after = f"({group['last-delivered-id']}"
        unread = await self.redis.xrange(stream, min=after, max="+", count=20)
        idle = oldest[0]["time_since_delivered"] if oldest else 0
        return {
            "queue": stage,
            "owner_group": name,
            "held_by": await self.holders(stream, name) or None,
            "waiting": group.get("lag"),
            "in_progress": group["pending"],
            "oldest_idle_s": round(idle / 1000, 1),
            "waiting_tasks": [task_of_entry(fields) for _, fields in unread],
            "oldest_waiting_s": age(unread[0][0]) if unread else None,
        }

    async def holders(self, stream: str, group: str) -> str:
        pending = await self.redis.xpending(stream, group)
        return ", ".join(
            [
                f"{await self.nickname(c['name'])} ({c['pending']})"
                for c in pending["consumers"]
            ]
        )

    # ---- tasks

    async def tasks(self, workers: dict) -> tuple[list[dict], dict]:
        """The newest tasks, and counts over all of them."""
        ids = list(await self.redis.smembers(self.store.key("tasks")))
        async with self.redis.pipeline(transaction=False) as pipe:
            for task_id in ids:
                pipe.hmget(self.store.task_key(task_id), "status", "created")
            found = await pipe.execute() if ids else []
        created = {
            task_id: float(at or 0)
            for task_id, (_, at) in zip(ids, found, strict=True)
        }
        newest = sorted(ids, key=lambda i: (created[i], i), reverse=True)
        rows = [await self.task_row(i, workers) for i in newest[:LISTED_TASKS]]
        return rows, count_statuses([status for status, _ in found], workers)

    async def task_row(self, task_id: str, workers: dict) -> dict:
        data = await self.store.task(task_id)
        result = json.loads(data.get("result", "{}"))
        who, at_work = who_worked(data, workers)
        history = await self.store.history(task_id)
        steps = run_steps(history)
        for step in steps:
            step["name"] = await self.nickname(step["agent"])
        author = who.get(data.get("editor") or "developer", "")
        repository = data.get("repository") or data.get("source")
        return {
            "id": task_id,
            "title": title_of(data.get("description", "")),
            "status": data.get("status"),
            "stage": current_stage(data, workers),
            "repository": repository or "sample",
            "attempts": data.get("attempts"),
            "developer": await self.person(author),
            "reviewer": await self.person(who["reviewer"]),
            "agent_id": at_work,
            "agent_ids": [a for a in dict.fromkeys(who.values()) if a],
            "commit": (data.get("commit") or result.get("commit", ""))[:8],
            "cost": dollars(data.get("cost")),
            "created": float(data.get("created", 0)),
            "steps": steps,
            **run_times(history, data.get("status", "")),
        }

    # ---- everything else

    async def server(self) -> dict:
        info = await self.redis.info()
        now = time.monotonic()
        cpu = info["used_cpu_sys"] + info["used_cpu_user"]
        percent, before = None, self.previous
        if before and now > before["at"]:
            used = (cpu - before["cpu"]) / (now - before["at"])
            percent = round(100 * used, 1)
        self.previous = {"at": now, "cpu": cpu}
        return {
            "memory": info["used_memory_human"],
            "cpu_percent": percent,
            "clients": info["connected_clients"],
            "ops_per_sec": info["instantaneous_ops_per_sec"],
            "uptime_s": info["uptime_in_seconds"],
        }

    async def usage(self) -> list[dict]:
        rows = []
        async for key in self.redis.scan_iter(self.store.key("usage", "*")):
            data = await self.redis.hgetall(key)
            rows.append(
                {
                    "provider": key.rsplit(":", 1)[1],
                    "tokens": data.get("tokens"),
                    # With a subscription: an API-price estimate, not a charge.
                    "cost_estimate": dollars(data.get("cost"), "n/a"),
                }
            )
        return rows

    async def memory(self) -> list[dict]:
        entries = await self.store.memory()
        return [{name: e[name] for name in MEMORY_FIELDS} for e in entries]

    async def activity(self) -> list[dict]:
        events = await self.redis.xrevrange(
            self.store.key("activity"), count=LISTED_EVENTS
        )
        return [
            {
                "id": entry_id,
                **fields,
                "name": await self.nickname(fields.get("agent", "")),
            }
            for entry_id, fields in events
        ]
