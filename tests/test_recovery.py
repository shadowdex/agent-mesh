"""Real worker processes against the real Redis from compose.yaml."""

import asyncio
import json
import os
import subprocess
import sys
import uuid

import pytest

from swarm import repo
from swarm.cli import submit
from swarm.config import ROOT, Settings
from swarm.models import Job, Result
from swarm.store import Store


@pytest.fixture
def env(tmp_path, monkeypatch):
    prefix = f"test-{uuid.uuid4().hex[:8]}"
    values = {"SWARM_PREFIX": prefix, "SWARM_HOME": str(tmp_path), "SWARM_IDLE_MS": "1500"}
    for name, value in values.items():
        monkeypatch.setenv(name, value)
    started: list[subprocess.Popen] = []

    def start(role, **extra):
        process = subprocess.Popen(
            [sys.executable, "-m", "swarm", "worker", role], cwd=ROOT, env={**os.environ, **extra}
        )
        started.append(process)
        return process

    yield start
    for process in started:
        process.kill()
        process.wait()

    async def cleanup():
        store = Store(Settings())
        async for key in store.redis.scan_iter(f"{prefix}:*"):
            await store.redis.delete(key)

    asyncio.run(cleanup())


async def wait_for(task_id, status, timeout=30):
    store = Store(Settings())
    async with asyncio.timeout(timeout):
        while (await store.task(task_id)).get("status") != status:
            await asyncio.sleep(0.1)
    return await store.task(task_id)


async def assert_no_duplicates(reviews=1):
    store = Store(Settings())
    assert await store.redis.xlen(store.stream("review")) == reviews
    for stage, group in (("develop", "developers"), ("review", "reviewers")):
        assert (await store.redis.xpending(store.stream(stage), group))["pending"] == 0


async def wait_no_pending(timeout=30):
    store = Store(Settings())
    async with asyncio.timeout(timeout):
        while (await store.redis.xpending(store.stream("develop"), "developers"))["pending"]:
            await asyncio.sleep(0.1)


@pytest.mark.parametrize("crash_at", ["before_save", "after_save"])
def test_job_recovers_after_worker_dies(env, crash_at):
    async def scenario():
        task_id = await submit(Settings(), "fix rounding")
        dying = env("developer", SWARM_CRASH_AT=crash_at)
        assert await asyncio.to_thread(dying.wait, 30) == 17
        env("developer")
        env("reviewer")
        task = await wait_for(task_id, "approved")
        await wait_no_pending()
        await assert_no_duplicates()
        assert json.loads(task["result"])["passed"]
        assert task["developer"].startswith("developer-")
        assert task["reviewer"].startswith("reviewer-")

    asyncio.run(scenario())


def test_rate_limit_requeues_without_using_an_attempt(env):
    async def scenario():
        task_id = await submit(Settings(), "fix rounding")
        env("developer", SWARM_MOCK_RATE_LIMIT="1", SWARM_MOCK_RETRY_AFTER="2")
        env("reviewer")
        await wait_for(task_id, "rate_limited")
        assert (await Store(Settings()).task(task_id))["attempts"] == "0"
        await wait_for(task_id, "approved")
        await assert_no_duplicates()

    asyncio.run(scenario())


def test_failed_review_sends_a_revision(env):
    async def scenario():
        task_id = await submit(Settings(), "fix rounding")
        env("developer", SWARM_MOCK_BAD_FIRST="1")
        env("reviewer")
        task = await wait_for(task_id, "approved")
        assert "done:develop:1" in task
        await assert_no_duplicates(reviews=2)

    asyncio.run(scenario())


def test_long_job_is_not_taken_over(env):
    async def scenario():
        task_id = await submit(Settings(), "fix rounding")
        env("developer", SWARM_MOCK_DELAY="4")
        env("developer", SWARM_MOCK_DELAY="4")
        env("reviewer")
        first = (await wait_for(task_id, "developing"))["owner"]
        await asyncio.sleep(3)  # twice the idle limit
        task = await Store(Settings()).task(task_id)
        assert (task["owner"], task["attempts"]) == (first, "1")
        await wait_for(task_id, "approved")
        await assert_no_duplicates()

    asyncio.run(scenario())


def test_stale_owner_cannot_save(env):
    async def scenario():
        settings = Settings()
        store = Store(settings)
        await store.submit("task-stale", "fix", repo.ensure_sample_repo(settings), "develop")
        job = Job(task_id="task-stale", stage="develop", revision=0)
        await store.begin(job, "slow")
        await store.begin(job, "fast")
        assert not await store.finish(job, "slow", Result(commit="a"), "approved", None)
        assert await store.finish(job, "fast", Result(commit="b"), "approved", None)
        assert await store.begin(job, "late") == 0

    asyncio.run(scenario())
