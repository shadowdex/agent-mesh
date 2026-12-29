import asyncio
import json
import os
import signal
import subprocess
import sys

import psutil
import pytest

from swarm import repo
from swarm.cli import submit
from swarm.config import ROOT, Settings
from swarm.limits import Bounds, Limits, check_room, is_draining, plan
from swarm.store import Store
from swarm.supervisor import Supervisor, run, stop_and_requeue
from tests.helpers import wait_for, write_config

LIMITS = Limits(
    max_workers=3,
    idle_retire_seconds=1,
    retire_order="newest",
    soft_cpu_percent=50,
    soft_memory_percent=25,
    resume_below_cpu_percent=40,
    resume_below_memory_percent=20,
    on_hard_limit="requeue_newest",
    hard_cpu_percent=75,
    hard_memory_percent=35,
    hard_samples=2,
)
BOUNDS = {"developer": Bounds(min=1, max=3), "reviewer": Bounds(min=1, max=2)}


def planned(running, jobs, draining=False, limits=LIMITS, busy=True):
    """`running` and `jobs` are (developer, reviewer) pairs."""
    counts = (dict(zip(BOUNDS, pair, strict=True)) for pair in (running, jobs))
    return plan(limits, BOUNDS, *counts, draining, busy)


def test_starts_minimums_then_follows_the_backlog():
    assert planned((1, 0), (9, 0))[0] == "reviewer"
    assert planned((1, 1), (9, 0))[0] == "developer"


def test_never_exceeds_total_or_role_maximum():
    assert planned((2, 1), (9, 9))[0] is None
    roomy = LIMITS.model_copy(update={"max_workers": 10})
    assert planned((3, 2), (9, 9), limits=roomy)[0] is None


def test_over_budget_starts_nothing_and_offers_extras_for_retirement():
    assert is_draining(LIMITS, False, 51, 1)
    assert is_draining(LIMITS, False, 1, 26)
    # Between resume and soft it keeps whatever state it was in.
    assert is_draining(LIMITS, True, 45, 1)
    assert not is_draining(LIMITS, False, 45, 1)
    assert not is_draining(LIMITS, True, 39, 19)
    assert planned((2, 1), (9, 9), draining=True) == (None, ["developer"])


def test_draining_with_nothing_running_still_staffs_a_stuck_queue():
    assert planned((1, 0), (0, 2), True, busy=False)[0] == "reviewer"
    assert planned((1, 0), (0, 2), True, busy=True)[0] is None


def test_every_role_must_have_room_to_run():
    check_room([1, 1, 0], 3)
    with pytest.raises(ValueError):
        check_room([1, 1, 0], 2)


async def statuses(store, tasks):
    return [(await store.task(task)).get("status") for task in tasks]


def test_supervisor_scales_up_and_cleans_up(env):
    command = [sys.executable, "-m", "swarm", "up"]
    slow = {**os.environ, "SWARM_MOCK_DELAY": "3"}

    async def most_agents(store, tasks):
        most = 0
        while await statuses(store, tasks) != ["approved"] * len(tasks):
            count = await store.redis.scard(store.key("agents"))
            most = max(most, count)
            await asyncio.sleep(0.2)
        return most

    async def scenario():
        store = Store(Settings())
        tasks = [await submit(Settings(), "fix rounding") for _ in range(3)]
        process = await asyncio.to_thread(
            subprocess.Popen, command, cwd=ROOT, env=slow
        )
        try:
            async with asyncio.timeout(30):
                assert 3 <= await most_agents(store, tasks) <= 4
        finally:
            process.send_signal(signal.SIGTERM)
            await asyncio.to_thread(process.wait, 60)
        assert await store.redis.scard(store.key("agents")) == 0

    asyncio.run(scenario())


class Meter:
    """Over the hard limit when told to be."""

    over = False

    def sample(self):
        return (90.0, 1.0) if self.over else (1.0, 1.0)


async def overload(store, tasks, meter, supervisor):
    """Go over the limit once two jobs run, until one is requeued."""
    while await statuses(store, tasks) != ["developing"] * 2:
        if supervisor.done():
            supervisor.result()  # show why it exited
        await asyncio.sleep(0.1)
    meter.over = True
    key = store.key("supervisor")
    while await store.redis.hget(key, "jobs_requeued") != "1":
        await asyncio.sleep(0.1)
    meter.over = False


async def check_requeued(store, tasks):
    stopped = [await store.task(task) for task in tasks]
    states = sorted((t["status"], t["attempts"]) for t in stopped)
    assert states == [("developing", "1"), ("queued", "0")]
    for task_id in tasks:
        await wait_for(task_id, "approved")
    assert await store.redis.xlen(store.stream("review")) == 2
    develop = store.stream("develop")
    pending = await store.redis.xpending(develop, "developers")
    assert pending["pending"] == 0


def test_hard_limit_requeues_the_newest_job(env, monkeypatch):
    monkeypatch.setenv("SWARM_MOCK_DELAY", "4")

    async def scenario():
        store, meter = Store(Settings()), Meter()
        tasks = [await submit(Settings(), "fix rounding") for _ in range(2)]
        supervisor = asyncio.create_task(run(Settings(), 0.3, meter))
        try:
            async with asyncio.timeout(40):
                await overload(store, tasks, meter, supervisor)
                await check_requeued(store, tasks)
        finally:
            supervisor.cancel()
            await asyncio.gather(supervisor, return_exceptions=True)

    asyncio.run(scenario())


# A worker whose model CLI runs in a session of its own, as ours do.
PARENT = """
import subprocess, sys, time
child = subprocess.Popen(["sleep", "60"], start_new_session=True)
print(child.pid, flush=True)
time.sleep(60)
"""


def test_stopping_a_worker_stops_its_model_too(env):
    async def scenario():
        worker = await asyncio.to_thread(
            subprocess.Popen,
            [sys.executable, "-c", PARENT],
            stdout=subprocess.PIPE,
            text=True,
        )
        model = psutil.Process(int(worker.stdout.readline()))
        await stop_and_requeue(Store(Settings()), "nobody", worker)
        gone, _ = await asyncio.to_thread(psutil.wait_procs, [model], 5)
        assert gone

    asyncio.run(scenario())


def test_a_lowered_maximum_retires_workers_despite_a_backlog():
    lower = LIMITS.model_copy(update={"max_workers": 2})
    assert planned((3, 1), (3, 0), limits=lower) == (None, ["developer"])


def test_a_paused_job_returns_without_any_worker(env, base_config):
    write_config(base_config, workers__developer__min=0)

    async def scenario():
        supervisor = Supervisor(Settings(), 0.1, Meter())
        store = supervisor.store
        await store.ensure_groups()
        later = {"stream": store.stream("develop"), "job": "{}"}
        scheduled = store.key("tasks", "scheduled")
        await store.redis.zadd(scheduled, {json.dumps(later): 1})
        supervisor.usable = False  # start nothing
        await supervisor.tick()
        assert await store.redis.zcard(scheduled) == 0
        assert await supervisor.count_jobs("developer") == 1

    asyncio.run(scenario())


def test_a_job_too_long_for_a_shutdown_is_queued_again(env, monkeypatch):
    monkeypatch.setenv("SWARM_MOCK_DELAY", "60")
    monkeypatch.setattr("swarm.supervisor.SHUTDOWN", 1)

    async def scenario():
        settings = Settings()
        store = Store(settings)
        base = repo.ensure_sample_repo(settings)
        await store.ensure_groups()
        await store.submit("task-long", "fix", base, "develop")
        supervisor = asyncio.create_task(run(settings, 0.2, Meter()))
        await wait_for("task-long", "developing")
        supervisor.cancel()
        await asyncio.gather(supervisor, return_exceptions=True)
        history = await store.history("task-long")
        assert history[-1]["kind"] == "requeued"

    asyncio.run(scenario())


def test_a_crashed_worker_leaves_the_dashboard(env):
    async def scenario():
        supervisor = Supervisor(Settings(), 0.1, Meter())
        redis, key = supervisor.store.redis, supervisor.store.key
        await supervisor.store.ensure_groups()
        supervisor.usable = False  # start nothing
        await redis.sadd(key("agents"), "developer-dead")
        supervisor.gone.append("developer-dead")
        await supervisor.tick()
        assert not await redis.sismember(key("agents"), "developer-dead")

    asyncio.run(scenario())
