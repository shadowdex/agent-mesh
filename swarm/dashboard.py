"""The dashboard's server. Binds to localhost: task data can contain code."""

import asyncio
import base64
import json
import os
import secrets
from pathlib import Path

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import (
    FileResponse,
    JSONResponse,
    Response,
    StreamingResponse,
)
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ValidationError
from redis.exceptions import RedisError
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import config_editor, disk
from . import tasks as task_factory
from .config import Settings
from .snapshot import Snapshot

STATIC = Path(__file__).parent / "static"
# No inline or third-party scripts: task text shown on this page is untrusted.
CSP = (
    "default-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; object-src 'none'; base-uri 'none'; "
    "frame-ancestors 'none'"
)
NO_REDIS = "Redis is not reachable"
UNREADABLE = (RedisError, OSError, ValueError, KeyError)


class NewTask(BaseModel):
    description: str = Field("", max_length=8000)
    repository: str = Field(task_factory.SAMPLE, max_length=100)
    check_only: bool = False
    role: str = Field("", max_length=30)  # empty: let triage decide


def trouble(error: Exception) -> str:
    """Why the state cannot be shown, on one line."""
    if isinstance(error, (RedisError, OSError)):
        return NO_REDIS
    if isinstance(error, KeyError):
        return f"swarm.toml: {error} is missing"
    return " ".join(f"swarm.toml cannot be read: {error}".split())


async def live(snapshot: Snapshot, request: Request | None, interval: float):
    """Server-sent events: the whole state now, then again every interval."""
    yield "retry: 2000\n\n"
    while request is None or not await request.is_disconnected():
        try:
            state = json.dumps(await snapshot.state())
            yield f"event: state\ndata: {state}\n\n"
        except UNREADABLE as error:
            yield f"event: unavailable\ndata: {trouble(error)}\n\n"
        await asyncio.sleep(interval)


def from_this_page(x_swarm: str) -> None:
    """Refuse requests another web page made with the browser's saved login.

    It cannot set this header without a CORS permission we never give.
    """
    if x_swarm != "1":
        raise HTTPException(403, "missing X-Swarm header")


async def in_thread(work, *args):
    """Run blocking settings work; its errors are the user's to fix."""
    try:
        return await asyncio.to_thread(work, *args)
    except config_editor.Stale as error:
        raise HTTPException(409, str(error)) from None
    except ValidationError as error:
        first = error.errors(include_input=False, include_url=False)[0]
        where = ".".join(map(str, first["loc"]))
        message = ": ".join(filter(None, [where, first["msg"]]))
        raise HTTPException(400, message) from None
    except KeyError as error:
        raise HTTPException(400, f"swarm.toml: {error} is missing") from None
    except (ValueError, OSError, RuntimeError) as error:
        raise HTTPException(400, str(error)) from None


def add_security(app: FastAPI, password: str) -> None:
    app.add_middleware(
        TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"]
    )
    login = base64.b64encode(f"swarm:{password}".encode()).decode()
    expected = f"Basic {login}".encode()

    @app.middleware("http")
    async def guard(request, call_next):
        given = request.headers.get("authorization", "").encode()
        if password and not secrets.compare_digest(given, expected):
            ask = {"WWW-Authenticate": 'Basic realm="swarm"'}
            return Response(status_code=401, headers=ask)
        response = await call_next(request)
        response.headers["content-security-policy"] = CSP
        response.headers["x-content-type-options"] = "nosniff"
        response.headers.setdefault("cache-control", "no-cache")
        return response


def add_pages(app: FastAPI) -> None:
    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.get("/")
    async def index():
        return FileResponse(STATIC / "index.html")

    @app.get("/logo.svg")
    async def logo():
        return FileResponse(STATIC / "logo.svg", media_type="image/svg+xml")


def add_settings(app: FastAPI, password: str) -> None:
    def writable(x_swarm: str) -> None:
        from_this_page(x_swarm)
        if not password:
            raise HTTPException(
                403, "set DASHBOARD_PASSWORD (swarm init) to edit settings"
            )

    async def current() -> dict:
        form = await in_thread(config_editor.read)
        return {"editable": bool(password), **form}

    @app.get("/api/config")
    async def read_config():
        return await current()

    @app.post("/api/config")
    async def save_config(
        changes: config_editor.Changes, x_swarm: str = Header("")
    ):
        writable(x_swarm)
        await in_thread(config_editor.save, changes)
        return await current()

    @app.post("/api/config/secret")
    async def save_secret(request: Request, x_swarm: str = Header("")):
        writable(x_swarm)
        await in_thread(config_editor.set_secret, *await secret_in(request))
        return await current()

    @app.post("/api/config/test")
    async def test_connection(
        probe: config_editor.Probe, x_swarm: str = Header("")
    ):
        writable(x_swarm)
        return {"checks": await in_thread(config_editor.test, probe)}


async def secret_in(request: Request) -> tuple[str, str]:
    """Parsed by hand: a validation error must never echo the value back."""
    try:
        body = await request.json()
        name, value = body["name"], body["value"]
    except (ValueError, KeyError, TypeError):
        name = value = None
    if not isinstance(name, str) or not isinstance(value, str):
        raise HTTPException(400, "expected a name and a value")
    return name, value


def add_tasks(app: FastAPI, settings: Settings, snapshot: Snapshot) -> None:
    @app.get("/api/repositories")
    async def repositories():
        return await in_thread(disk.repository_list, settings)

    @app.post("/api/tasks")
    async def new_task(body: NewTask, x_swarm: str = Header("")):
        from_this_page(x_swarm)
        try:
            return await start_task(settings, body)
        except task_factory.ChecksFailed as failed:
            return JSONResponse({"checks": failed.checks}, status_code=409)
        except (ValueError, RuntimeError) as error:
            raise HTTPException(400, str(error)) from None

    @app.get("/api/tasks/{task_id}")
    async def task_detail(task_id: str):
        if found := await snapshot.detail(task_id):
            return found
        raise HTTPException(404, "no such task")


async def start_task(settings: Settings, body: NewTask) -> dict:
    if body.check_only:
        return {"checks": await task_factory.check(settings, body.repository)}
    description = body.description.strip()
    if not description:
        raise HTTPException(422, "describe the task")
    task_id, checks = await task_factory.create(
        settings, description, body.repository, role=body.role
    )
    return {"task_id": task_id, "checks": checks}


def add_state(app: FastAPI, snapshot: Snapshot) -> None:
    @app.exception_handler(RedisError)
    async def no_redis(_request, _error):
        return JSONResponse({"detail": NO_REDIS}, status_code=503)

    @app.get("/api/state")
    async def state():
        try:
            return await snapshot.state()
        except UNREADABLE as error:
            raise HTTPException(503, trouble(error)) from None

    @app.get("/api/stream")
    async def stream(request: Request):
        return StreamingResponse(
            live(snapshot, request, 1.0), media_type="text/event-stream"
        )


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()
    snapshot = Snapshot(settings)
    password = os.environ.get("DASHBOARD_PASSWORD", "")
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    add_security(app, password)
    add_pages(app)
    add_settings(app, password)
    add_tasks(app, settings, snapshot)
    add_state(app, snapshot)
    return app


def serve(settings: Settings, port: int) -> None:
    import uvicorn

    uvicorn.run(
        create_app(settings),
        host="127.0.0.1",
        port=port,
        log_level="warning",
        # Open live streams never end by themselves.
        timeout_graceful_shutdown=2,
    )
