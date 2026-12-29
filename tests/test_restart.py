import asyncio
import os
import plistlib
import signal
import subprocess
import sys

import psutil
import pytest
from redis.exceptions import ConnectionError as RedisConnectionError

from swarm import service
from swarm.cli import submit
from swarm.config import ROOT, Settings
from swarm.limits import Meter
from swarm.store import Store
from swarm.supervisor import (
    Supervisor,
    forget_dead_agents,
    stamp,
    wait_for_redis,
)
from tests.helpers import wait_for, write_config


def start_swarm(**extra):
    return subprocess.Popen(
        [sys.executable, "-m", "swarm", "up"],
        cwd=ROOT,
        env={**os.environ, **extra},
    )


@pytest.mark.parametrize(
    "workers_die_too", [True, False], ids=["all killed", "supervisor only"]
)
def test_a_task_survives_an_abrupt_restart(env, workers_die_too):
    async def scenario():
        settings = Settings()
        first = start_swarm(SWARM_MOCK_DELAY="4")
        second = None
        try:
            task_id = await submit(
                settings, "Fix half-cent rounding in line_total", checks=False
            )
            await wait_for(task_id, "developing")
            workers = psutil.Process(first.pid).children()
            first.send_signal(signal.SIGKILL)
            first.wait()
            if workers_die_too:
                for worker in workers:
                    worker.kill()
            second = start_swarm()
            await wait_for(task_id, "approved", timeout=60)
            # Nothing from the first run is left running beside the new workers.
            _, still_there = await asyncio.to_thread(
                psutil.wait_procs, workers, 20
            )
            assert not still_there
        finally:
            for process in (first, second):
                if process and process.poll() is None:
                    process.terminate()
                    process.wait(timeout=60)

    asyncio.run(scenario())


def test_service_files_restart_the_swarm_and_hold_no_secret(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("REDIS_PASSWORD", "very-secret")
    mac = service.files("darwin", tmp_path)
    for content in mac.values():
        plist = plistlib.loads(content)
        assert plist["RunAtLoad"] and plist["KeepAlive"]
        assert list(plist["EnvironmentVariables"]) == ["PATH"]
    assert sorted(
        plistlib.loads(c)["ProgramArguments"][-1] for c in mac.values()
    ) == ["dashboard", "up"]
    linux = service.files("linux", tmp_path)
    assert all(
        b"Restart=always" in c and b"very-secret" not in c
        for c in linux.values()
    )


def test_dry_run_writes_nothing(tmp_path, capsys):
    home = tmp_path / "home"
    assert (
        service.run("install", dry_run=True, platform="darwin", home=home) == 0
    )
    assert "launchctl bootstrap" in capsys.readouterr().out
    assert not home.exists()


def test_supervisor_waits_for_redis_and_can_be_stopped():
    async def scenario():
        # Nothing listens there.
        store = Store(Settings(redis_url="redis://127.0.0.1:1/0"))
        stop = asyncio.Event()
        waiting = asyncio.create_task(wait_for_redis(store, stop, 0.05))
        await asyncio.sleep(0.3)
        assert not waiting.done()
        stop.set()
        assert await waiting is False

    asyncio.run(scenario())


def test_agents_that_did_not_survive_are_forgotten(env):
    async def scenario():
        store = Store(Settings())
        for agent in ("dead", "alive"):
            await store.redis.sadd(store.key("agents"), agent)
            await store.redis.hset(
                store.key("agent", agent), "role", "developer"
            )
        await store.redis.set(
            store.key("agent", "alive") + ":heartbeat", "1", ex=30
        )
        await forget_dead_agents(store)
        assert await store.redis.smembers(store.key("agents")) == {"alive"}

    asyncio.run(scenario())


def test_supervisor_restores_queues_redis_lost(env):
    async def scenario():
        settings = Settings()
        supervisor = Supervisor(settings, 0.1, Meter())
        store = supervisor.store
        await supervisor.prepare()
        await store.redis.delete(store.stream("develop"))
        assert await supervisor.count_jobs("developer") == 0
        await supervisor.prepare()
        assert await store.redis.exists(store.stream("develop"))

    asyncio.run(scenario())


def test_an_edit_made_while_redis_is_down_is_applied_later(base_config):
    async def scenario():
        settings = Settings(redis_url="redis://127.0.0.1:1/0")
        supervisor = Supervisor(settings, 0.1, Meter())
        write_config(base_config, workers__developer__max=2)
        with pytest.raises(RedisConnectionError):
            await supervisor.reload()
        assert supervisor.seen != stamp()  # so the next tick tries again

    asyncio.run(scenario())


def test_supervisor_outlives_a_broken_file_after_an_outage(base_config):
    async def scenario():
        supervisor = Supervisor(Settings(), 0.1, Meter())
        good = base_config.read_text()
        base_config.write_text("[broken")
        await supervisor.prepare()
        assert not supervisor.ready
        base_config.write_text(good)
        await supervisor.prepare()
        assert supervisor.ready

    asyncio.run(scenario())
