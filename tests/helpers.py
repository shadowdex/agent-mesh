"""Shared by the tests: configuration files, waiting, a signed-in browser."""

import asyncio
import tomllib

from fastapi.testclient import TestClient

from swarm.config import ROOT, Settings
from swarm.dashboard import create_app
from swarm.store import Store

ALL = ("triage", "developer", "reviewer", "security_reviewer")
HEADERS = {"x-swarm": "1"}
AUTH = ("swarm", "pw")


def write_config(path, roles=("developer", "reviewer"), **changes):
    """swarm.toml with some of its roles, and `section__key=value` changes."""
    config = tomllib.loads((ROOT / "swarm.toml").read_text())
    workers = config["workers"].items()
    config["workers"] = {role: c for role, c in workers if role in roles}
    for dotted, value in changes.items():
        *parents, key = dotted.split("__")
        section = config
        for parent in parents:
            section = section[parent]
        section[key] = value
    path.write_text(to_toml(config))
    return path


def to_toml(config: dict) -> str:
    def value(v):
        if isinstance(v, bool):
            return "true" if v else "false"
        if isinstance(v, str):
            return f'"{v}"'
        if isinstance(v, list):
            return "[" + ", ".join(value(i) for i in v) + "]"
        return str(v)

    lines = []

    def table(prefix, data):
        lines.append(f"[{prefix}]")
        lines.extend(
            f"{k} = {value(v)}"
            for k, v in data.items()
            if not isinstance(v, dict)
        )
        for k, v in data.items():
            if isinstance(v, dict):
                table(f"{prefix}.{k}", v)

    for name, data in config.items():
        table(name, data)
    return "\n".join(lines) + "\n"


async def wait_for(task_id, status, timeout=30):
    store = Store(Settings())
    async with asyncio.timeout(timeout):
        while (await store.task(task_id)).get("status") != status:
            await asyncio.sleep(0.1)
    return await store.task(task_id)


def client(**options) -> TestClient:
    app = create_app(Settings())
    return TestClient(app, base_url="http://127.0.0.1", **options)


def signed_in() -> TestClient:
    """A client that may change settings."""
    http = client(headers=HEADERS)
    http.auth = AUTH
    return http


def save(http: TestClient, **changes):
    version = http.get("/api/config").json()["version"]
    return http.post("/api/config", json={"version": version, **changes})
