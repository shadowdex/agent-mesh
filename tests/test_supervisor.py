import asyncio
import os
import signal
import subprocess
import sys
from pathlib import Path

from swarm.cli import submit
from swarm.config import ROOT, Settings
from swarm.store import Store
from swarm.supervisor import Bounds, Limits, is_draining, plan, run
from tests.test_recovery import env, wait_for  # noqa: F401  (env is a fixture)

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


def counts(developer, reviewer):
    return {"developer": developer, "reviewer": reviewer}


def test_starts_minimums_then_follows_the_backlog():
    assert plan(LIMITS, BOUNDS, counts(1, 0), counts(9, 0), False)[0] == "reviewer"
    assert plan(LIMITS, BOUNDS, counts(1, 1), counts(9, 0), False)[0] == "developer"


def test_never_exceeds_total_or_role_maximum():
    assert plan(LIMITS, BOUNDS, counts(2, 1), counts(9, 9), False)[0] is None
    roomy = LIMITS.model_copy(update={"max_workers": 10})
    assert plan(roomy, BOUNDS, counts(3, 2), counts(9, 9), False)[0] is None


def test_over_budget_starts_nothing_and_offers_extras_for_retirement():
    assert is_draining(LIMITS, False, 51, 1) and is_draining(LIMITS, False, 1, 26)
    # Between resume and soft it keeps whatever state it was in.
    assert is_draining(LIMITS, True, 45, 1)
    assert not is_draining(LIMITS, False, 45, 1)
    assert not is_draining(LIMITS, True, 39, 19)
    assert plan(LIMITS, BOUNDS, counts(2, 1), counts(9, 9), True) == (None, ["developer"])


def test_supervisor_scales_up_and_cleans_up(env, tmp_path):  # noqa: F811
    config = tmp_path / "swarm.toml"
    config.write_text(Path(os.environ["SWARM_CONFIG"]).read_text())
    extra = {**os.environ, "SWARM_CONFIG": str(config), "SWARM_MOCK_DELAY": "3"}

    async def scenario():
        tasks = [await submit(Settings(), "fix rounding") for _ in range(3)]
        process = subprocess.Popen([sys.executable, "-m", "swarm", "up"], cwd=ROOT, env=extra)  # noqa: ASYNC220
        try:
            store = Store(Settings())
            most = 0
            async with asyncio.timeout(30):
                while [(await store.task(t)).get("status") for t in tasks] != ["approved"] * 3:
                    most = max(most, await store.redis.scard(store.key("agents")))
                    await asyncio.sleep(0.2)
            assert 3 <= most <= 4
        finally:
            process.send_signal(signal.SIGTERM)
            await asyncio.to_thread(process.wait, 60)
        assert await Store(Settings()).redis.scard(store.key("agents")) == 0

    asyncio.run(scenario())


def test_draining_with_nothing_running_still_staffs_a_stuck_queue():
    assert plan(LIMITS, BOUNDS, counts(1, 0), counts(0, 2), True, busy=False)[0] == "reviewer"
    assert plan(LIMITS, BOUNDS, counts(1, 0), counts(0, 2), True, busy=True)[0] is None


def test_hard_limit_requeues_the_newest_job(env, monkeypatch):  # noqa: F811
    monkeypatch.setenv("SWARM_MOCK_DELAY", "4")

    async def scenario():
        store = Store(Settings())

        class Meter:
            """Calm until two jobs run, then over the hard limit until one is requeued."""

            def __init__(self):
                self.over = self.done = False

            def sample(self):
                return (90.0, 1.0) if self.over and not self.done else (1.0, 1.0)

        meter = Meter()
        tasks = [await submit(Settings(), "fix rounding") for _ in range(2)]
        supervisor = asyncio.create_task(run(Settings(), interval=0.3, meter=meter))
        try:
            async with asyncio.timeout(40):
                while [(await store.task(t)).get("status") for t in tasks] != ["developing"] * 2:
                    if supervisor.done():
                        supervisor.result()  # show why it exited
                    await asyncio.sleep(0.1)
                meter.over = True
                while (await store.redis.hget(store.key("supervisor"), "jobs_requeued")) != "1":
                    await asyncio.sleep(0.1)
                meter.done = True
                stopped = [await store.task(t) for t in tasks]
                assert sorted(t["status"] for t in stopped) == ["developing", "queued"]
                assert sorted(t["attempts"] for t in stopped) == ["0", "1"]
                for task_id in tasks:
                    await wait_for(task_id, "approved")
            assert await store.redis.xlen(store.stream("review")) == 2
            assert (await store.redis.xpending(store.stream("develop"), "developers"))["pending"] == 0
        finally:
            supervisor.cancel()
            await asyncio.gather(supervisor, return_exceptions=True)

    asyncio.run(scenario())
