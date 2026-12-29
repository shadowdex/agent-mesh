"""Monitoring page and new-task form. Bind to localhost: task data can contain code."""

import base64
import json
import os
import secrets
import time
from pathlib import Path

from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import tasks as task_factory
from .config import Settings
from .roles import ACTIVE, ROLE_OF
from .store import GROUPS, Store

STATIC = Path(__file__).parent / "static"
NAMES = ["Ada", "Bix", "Cleo", "Dot", "Echo", "Fern", "Gus", "Hopper", "Iris", "Juno", "Kit", "Lumo", "Mika", "Nova", "Otto", "Pip", "Quill", "Remy", "Sol", "Tess", "Umi", "Vega", "Wren", "Zed"]


class NewTask(BaseModel):
    description: str = Field("", max_length=8000)
    repository: str = Field(task_factory.SAMPLE, max_length=100)
    check_only: bool = False


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()
    store = Store(settings)
    redis = store.redis
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])
    previous: dict = {}
    password = os.environ.get("DASHBOARD_PASSWORD", "")

    @app.middleware("http")
    async def login(request, call_next):
        if password:
            expected = "Basic " + base64.b64encode(f"swarm:{password}".encode()).decode()
            given = request.headers.get("authorization", "")
            if not secrets.compare_digest(given.encode(), expected.encode()):
                return Response(status_code=401, headers={"WWW-Authenticate": 'Basic realm="swarm"'})
        return await call_next(request)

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
            working = {status: ROLE_OF[stage] for stage, status in ACTIVE.items()}
            if role := working.get(data.get("status")):
                who[role] = holder
            elif data.get("status") == "approved":
                who["reviewer"] = who["reviewer"] or holder  # tasks from before this field
            rows.append(
                {
                    "id": task_id,
                    "status": data.get("status"),
                    "repository": data.get("repository") or data.get("source") or "sample",
                    "attempts": data.get("attempts"),
                    "developer": await person(who["developer"]),
                    "reviewer": await person(who["reviewer"]),
                    "commit": (data.get("commit") or result.get("commit", ""))[:8],
                    "cost": f"${float(data['cost']):.3f}" if data.get("cost") else "",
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

    @app.get("/api/repositories")
    async def repository_names():
        return list(task_factory.repositories())

    @app.post("/api/tasks")
    async def new_task(body: NewTask, x_swarm: str = Header("")):
        # Another web page cannot set this header without a CORS permission we never give,
        # so it cannot create tasks with the browser's saved login.
        if x_swarm != "1":
            raise HTTPException(403, "missing X-Swarm header")
        try:
            if body.check_only:
                return {"checks": await task_factory.check(settings, body.repository)}
            if not body.description.strip():
                raise HTTPException(422, "describe the task")
            task_id, checks = await task_factory.create(
                settings, body.description.strip(), body.repository
            )
        except task_factory.ChecksFailed as failed:
            return JSONResponse({"checks": failed.checks}, status_code=409)
        except (ValueError, RuntimeError) as error:
            raise HTTPException(400, str(error)) from None
        return {"task_id": task_id, "checks": checks}

    @app.get("/api/state")
    async def state():
        usage = []
        async for key in redis.scan_iter(store.key("usage", "*")):
            data = await redis.hgetall(key)
            usage.append(
                {
                    "provider": key.rsplit(":", 1)[1],
                    "tokens": data.get("tokens"),
                    # For subscriptions this is an API-price estimate, not a charge.
                    "cost_estimate": f"${float(data['cost']):.3f}" if data.get("cost") else "n/a",
                }
            )
        return {
            "redis": [await server()],
            "limits": [row] if (row := await redis.hgetall(store.key("supervisor"))) else [],
            "agents": await agents(),
            "queues": await queues(),
            "tasks": await tasks(),
            "usage": usage,
            "memory": [
                {k: e[k] for k in ("name", "version", "kind", "value", "source")}
                for e in await store.memory()
            ],
            "activity": [
                {"id": entry_id, **fields, "name": await nickname(fields.get("agent", ""))}
                for entry_id, fields in await redis.xrevrange(store.key("activity"), count=30)
            ],
        }

    return app
