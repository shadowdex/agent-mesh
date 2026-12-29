import asyncio
import os
import subprocess
import sys
import uuid

import pytest

from swarm import config as swarm_config
from swarm import config_editor
from swarm.config import ROOT, Settings, load_dotenv, reload_dotenv
from swarm.store import Store
from tests.helpers import write_config

# Redis password comes from .env; everything else is controlled by the tests.
load_dotenv()
# Treat it as exported by the shell, so a test's own .env never drops it.
swarm_config._from_file.clear()


@pytest.fixture(autouse=True)
def base_config(tmp_path, monkeypatch):
    path = write_config(tmp_path / "base.toml")
    monkeypatch.setenv("SWARM_CONFIG", str(path))
    monkeypatch.setenv("SWARM_ENV_FILE", str(tmp_path / "no.env"))
    return path


async def delete_keys(prefix):
    store = Store(Settings())
    async for key in store.redis.scan_iter(f"{prefix}:*"):
        await store.redis.delete(key)


@pytest.fixture
def env(tmp_path, monkeypatch):
    """A swarm of its own. Call it to start a worker."""
    prefix = f"test-{uuid.uuid4().hex[:8]}"
    monkeypatch.setenv("SWARM_PREFIX", prefix)
    monkeypatch.setenv("SWARM_HOME", str(tmp_path))
    monkeypatch.setenv("SWARM_IDLE_MS", "1500")
    started: list[subprocess.Popen] = []

    def start(role, **extra):
        command = [sys.executable, "-m", "swarm", "worker", role]
        environment = {**os.environ, **extra}
        process = subprocess.Popen(command, cwd=ROOT, env=environment)
        started.append(process)
        return process

    yield start
    for process in started:
        process.kill()
        process.wait()
    asyncio.run(delete_keys(prefix))


@pytest.fixture
def files(tmp_path, monkeypatch):
    """A copy of swarm.toml and a .env, both editable from the dashboard."""
    config, dotenv = tmp_path / "swarm.toml", tmp_path / "settings.env"
    config.write_text((ROOT / "swarm.toml").read_text())
    password = os.environ.get("REDIS_PASSWORD", "")
    dotenv.write_text(f"REDIS_PASSWORD={password}\n")
    monkeypatch.setenv("SWARM_CONFIG", str(config))
    monkeypatch.setenv("SWARM_ENV_FILE", str(dotenv))
    monkeypatch.setenv("DASHBOARD_PASSWORD", "pw")
    for name in config_editor.secret_names():
        monkeypatch.delenv(name, raising=False)
    yield config, dotenv
    dotenv.write_text("")
    reload_dotenv()
