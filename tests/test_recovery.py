"""Real worker processes against the real Redis from compose.yaml."""

import asyncio
import json

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError

from swarm import repo
from swarm.cli import submit
from swarm.config import Settings
from swarm.models import Job, Outcome, Result
from swarm.store import Store
from swarm.worker import Worker
from tests.helpers import wait_for


async def pending(stage, group):
    store = Store(Settings())
    return (await store.redis.xpending(store.stream(stage), group))["pending"]


async def assert_no_duplicates(reviews=1):
    store = Store(Settings())
    assert await store.redis.xlen(store.stream("review")) == reviews
    async with asyncio.timeout(10):  # acknowledged just after the save
        while await pending("review", "reviewers"):
            await asyncio.sleep(0.05)
    assert await pending("develop", "developers") == 0


async def wait_no_pending(timeout=30):
    async with asyncio.timeout(timeout):
        while await pending("develop", "developers"):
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
        task = await wait_for(task_id, "rate_limited")
        assert (task["attempts"], task["stage"]) == ("0", "develop")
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


def test_stale_owner_cannot_save_anything(env):
    async def scenario():
        settings = Settings()
        store = Store(settings)
        base = repo.ensure_sample_repo(settings)
        await store.submit("task-stale", "fix", base, "develop")
        job = Job(task_id="task-stale", stage="develop", revision=0)
        await store.begin(job, "slow")
        await store.begin(job, "fast")
        slow = Outcome(Result(), "approved", fields={"commit": "a"})
        assert not await store.finish(job, "slow", slow)
        assert "commit" not in await store.task("task-stale")
        fast = Outcome(Result(), "approved", fields={"commit": "b"})
        assert await store.finish(job, "fast", fast)
        assert (await store.task("task-stale"))["commit"] == "b"
        assert await store.begin(job, "late") == 0

    asyncio.run(scenario())


def test_giving_up_says_what_went_wrong(env):
    async def scenario():
        store = Store(Settings())
        repo.ensure_sample_repo(Settings())
        # Git cannot check out this commit, so every attempt fails.
        await store.submit("task-broken", "fix", "0" * 40, "develop")
        env("developer")
        task = await wait_for("task-broken", "needs_human")
        assert "git" in json.loads(task["result"])["detail"]
        kinds = [e["kind"] for e in await store.history("task-broken")]
        assert kinds.count("failed") == 3

    asyncio.run(scenario())


def test_a_worker_that_lost_its_job_stops_working_on_it(env, monkeypatch):
    monkeypatch.setenv("SWARM_MOCK_DELAY", "20")

    async def scenario():
        settings = Settings()
        worker = Worker("developer", settings)
        store, base = worker.store, repo.ensure_sample_repo(settings)
        await store.submit("task-lost", "fix", base, "develop")
        entry = await store.claim("develop", worker.id)
        working = asyncio.create_task(worker.handle(*entry))
        await wait_for("task-lost", "developing")
        key = store.task_key("task-lost")
        await store.redis.hset(key, "owner", "someone:else")
        async with asyncio.timeout(5):
            await working
        assert "commit" not in await store.task("task-lost")

    asyncio.run(scenario())


def test_a_claim_outlives_a_short_redis_failure(env):
    async def scenario():
        worker = Worker("developer", Settings())
        job = Job(task_id="task-x", stage="develop", revision=0)
        answers = [RedisConnectionError("cut"), True, False]

        async def touch(*_args):
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer

        worker.store.touch = touch
        work = asyncio.create_task(asyncio.sleep(60))
        await worker.keep_claim(job, "me", "1-0", work)
        await asyncio.gather(work, return_exceptions=True)
        assert work.cancelled() and not answers

    asyncio.run(scenario())


def test_the_heartbeat_outlives_a_short_redis_failure(env, monkeypatch):
    async def scenario():
        worker = Worker("developer", Settings())
        beats = []

        async def beat():
            beats.append(1)
            if len(beats) == 1:
                raise RedisConnectionError("cut")

        monkeypatch.setattr(worker, "beat", beat)
        task = asyncio.create_task(worker.heartbeat())
        await asyncio.sleep(1.3)
        assert len(beats) == 2 and not task.done()
        task.cancel()

    asyncio.run(scenario())


def test_stopping_the_worker_is_not_mistaken_for_a_lost_job(env, monkeypatch):
    async def scenario():
        worker = Worker("developer", Settings())
        job = Job(task_id="task-x", stage="develop", revision=0)
        started = asyncio.Event()

        async def work(*_args):
            started.set()
            await asyncio.sleep(60)

        monkeypatch.setattr(worker, "work", work)
        attempt = asyncio.create_task(worker.attempt(job, "me", "1-0"))
        await started.wait()
        attempt.cancel()
        with pytest.raises(asyncio.CancelledError):
            await attempt

    asyncio.run(scenario())
