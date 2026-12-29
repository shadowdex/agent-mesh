"""Monitoring page; it only writes agent nicknames. Bind to localhost: task data can contain code."""

import json
import time
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .config import Settings
from .store import GROUPS, Store

STATIC = Path(__file__).parent / "static"
NAMES = ["Ada", "Bix", "Cleo", "Dot", "Echo", "Fern", "Gus", "Hopper", "Iris", "Juno", "Kit", "Lumo", "Mika", "Nova", "Otto", "Pip", "Quill", "Remy", "Sol", "Tess", "Umi", "Vega", "Wren", "Zed"]


def create_app(settings: Settings | None = None) -> FastAPI:
    store = Store(settings or Settings())
    redis = store.redis
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])
    previous: dict = {}

    async def nickname(agent_id: str) -> str:
        """Given out once and kept, so finished tasks still name a departed agent."""
        if not agent_id:
            return ""
        key = store.key("nicknames")
        if name := await redis.hget(key, agent_id):
            return name
        n = await redis.incr(store.key("nicknames", "count")) - 1
        name = NAMES[n % len(NAMES)] + (f" {n // len(NAMES) + 1}" if n >= len(NAMES) else "")
        await redis.hsetnx(key, agent_id, name)
        return await redis.hget(key, agent_id)

    async def agents() -> list[dict]:
        rows = []
        for agent_id in sorted(await redis.smembers(store.key("agents"))):
            key = store.key("agent", agent_id)
            data = await redis.hgetall(key)
            if not data:
                await redis.srem(store.key("agents"), agent_id)  # expired registration
                continue
            alive = await redis.exists(f"{key}:heartbeat")
            if not alive:
                data["task"] = ""  # the Queues and Tasks panels show who holds it now
            name = await nickname(agent_id)
            status = "alive" if alive else "lost"
            rows.append({"name": name, **data, "status": status, "id": agent_id})
        return rows

    async def queues() -> list[dict]:
        rows = []
        for stage, group in GROUPS.items():
            stream = store.stream(stage)
            if not await redis.exists(stream):
                continue
            for info in await redis.xinfo_groups(stream):
                oldest = await redis.xpending_range(stream, group, min="-", max="+", count=1)
                summary = await redis.xpending(stream, group)
                holders = ", ".join(
                    [f"{await nickname(c['name'])} ({c['pending']})" for c in summary["consumers"]]
                )
                rows.append(
                    {
                        "queue": stage,
                        "owner_group": info["name"],
                        "held_by": holders or None,
                        "waiting": info.get("lag"),
                        "in_progress": info["pending"],
                        "oldest_idle_s": round(oldest[0]["time_since_delivered"] / 1000, 1)
                        if oldest
                        else 0,
                    }
                )
        rows.append({"queue": "scheduled", "waiting": await redis.zcard(store.key("tasks", "scheduled"))})
        rows.append({"queue": "dead", "waiting": await redis.xlen(store.key("tasks", "dead"))})
        return rows

    async def person(agent_id: str) -> str:
        if not agent_id:
            return ""
        alive = await redis.exists(store.key("agent", agent_id) + ":heartbeat")
        return await nickname(agent_id) + ("" if alive else " (stopped)")

    async def tasks() -> list[dict]:
        rows = []
        for task_id in sorted(await redis.smembers(store.key("tasks")))[-50:]:
            data = await store.task(task_id)
            result = json.loads(data.get("result", "{}"))
            who = {role: data.get(role, "") for role in ("developer", "reviewer")}
            holder = data.get("owner", "").split(":")[0]
            if data.get("status") in ("developing", "reviewing"):
                who["developer" if data["status"] == "developing" else "reviewer"] = holder
            elif data.get("status") == "approved":
                who["reviewer"] = who["reviewer"] or holder  # tasks from before this field
            rows.append(
                {
                    "id": task_id,
                    "status": data.get("status"),
                    "attempts": data.get("attempts"),
                    "developer": await person(who["developer"]),
                    "reviewer": await person(who["reviewer"]),
                    "commit": result.get("commit", "")[:8],
                }
            )
        return rows

    async def server() -> dict:
        info = await redis.info()
        now, cpu = time.monotonic(), info["used_cpu_sys"] + info["used_cpu_user"]
        percent = None
        if previous and now > previous["at"]:
            percent = round(100 * (cpu - previous["cpu"]) / (now - previous["at"]), 1)
        previous.update(at=now, cpu=cpu)
        return {
            "memory": info["used_memory_human"],
            "cpu_percent": percent,
            "clients": info["connected_clients"],
            "ops_per_sec": info["instantaneous_ops_per_sec"],
            "uptime_s": info["uptime_in_seconds"],
        }

    @app.get("/")
    async def index():
        return FileResponse(STATIC / "index.html")

    @app.get("/api/state")
    async def state():
        usage = [
            {"provider": key.rsplit(":", 1)[1], "tokens": await redis.hget(key, "tokens"), "cost": "n/a"}
            async for key in redis.scan_iter(store.key("usage", "*"))
        ]
        return {
            "redis": [await server()],
            "limits": [row] if (row := await redis.hgetall(store.key("supervisor"))) else [],
            "agents": await agents(),
            "queues": await queues(),
            "tasks": await tasks(),
            "usage": usage,
            "activity": [
                {"id": entry_id, **fields, "name": await nickname(fields.get("agent", ""))}
                for entry_id, fields in await redis.xrevrange(store.key("activity"), count=30)
            ],
        }

    return app
