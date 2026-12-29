"""One agent process: claims jobs, keeps hold of them, saves the outcome."""

import asyncio
import logging
import os
import signal
import socket
import time
import uuid

from pydantic import ValidationError
from redis.exceptions import RedisError

from .config import Settings
from .models import Job, Outcome, Result
from .providers import RateLimited
from .steps import OverBudget, Steps
from .store import Store

log = logging.getLogger("swarm")
BUDGET_RETRY = 3600
AGENT_TTL = 3600
NO_JOB = {"task": "", "entry": "", "stage": "", "job": "", "started": ""}


def crash_point(name: str) -> None:
    """Die abruptly, as a killed process would. For the recovery tests."""
    if os.environ.get("SWARM_CRASH_AT") == name:
        os._exit(17)


def new_agent_id(role: str) -> str:
    host = socket.gethostname().split(".")[0]
    return f"{role}-{host}-{uuid.uuid4().hex[:6]}"


class Worker:
    def __init__(self, role: str, settings: Settings):
        self.settings = settings
        self.store = Store(settings)
        self.steps = Steps(role, settings, self.store)
        self.role = role
        self.id = os.environ.get("SWARM_AGENT_ID") or new_agent_id(role)
        self.key = self.store.key("agent", self.id)
        self.cooldown = self.store.key("cooldown", self.steps.account)
        self.stopping = asyncio.Event()
        # What the supervisor needs to requeue the job if it stops us.
        self.current = dict(NO_JOB)

    # ---- life of the process

    async def run(self) -> None:
        await self.store.ensure_groups()
        # On SIGTERM, finish the current job, then leave.
        loop = asyncio.get_running_loop()
        loop.add_signal_handler(signal.SIGTERM, self.stopping.set)
        beat = asyncio.create_task(self.heartbeat())
        log.info("%s ready", self.id)
        try:
            while not self.stopping.is_set():
                if beat.done():
                    beat.result()  # surface a failed heartbeat
                await self.take_one()
        finally:
            beat.cancel()
        await self.store.forget_agent(self.id)
        log.info("%s stopped", self.id)

    async def take_one(self) -> None:
        await self.store.promote_due()
        if await self.must_wait():
            await asyncio.sleep(0.5)
            return
        entry = await self.store.claim(self.steps.stage, self.id)
        if entry:
            await self.handle(*entry)

    async def must_wait(self) -> bool:
        # Set by the supervisor while the swarm is over its resource budget.
        reasons = [self.store.key("throttle")]
        # A rate limit is the account's, so every worker using it waits.
        if self.steps.provider and self.steps.model != "mock":
            reasons.append(self.cooldown)
        return bool(await self.store.redis.exists(*reasons))

    async def heartbeat(self) -> None:
        while True:
            try:
                await self.beat()
            except RedisError as error:  # a job in hand outlives this
                log.warning("heartbeat not sent: %s", error)
            await asyncio.sleep(1)

    async def beat(self) -> None:
        redis = self.store.redis
        ttl = max(3, self.settings.idle_ms // 1000)
        about = {
            "role": self.role,
            "model": self.steps.model,
            "model_name": self.steps.config.get("model", ""),
            "auth": self.steps.auth,
        }
        await redis.sadd(self.store.key("agents"), self.id)
        await redis.hset(self.key, mapping=about | self.current)
        await redis.expire(self.key, AGENT_TTL)
        await redis.set(f"{self.key}:heartbeat", "1", ex=ttl)

    # ---- one job

    async def handle(self, entry_id: str, fields: dict) -> None:
        job = self.read_job(fields)
        if not job:
            log.error("dropping malformed job %s", entry_id)
            await self.store.bury(self.steps.stage, entry_id, fields)
            return
        owner = f"{self.id}:{uuid.uuid4().hex}"
        attempt = await self.store.begin(job, owner)
        if attempt <= 0:
            log.info("%s %s already handled", job.task_id, job.stage)
            await self.store.ack(job.stage, entry_id)
        elif attempt > self.settings.max_attempts:
            await self.give_up(job, owner, entry_id)
        else:
            await self.attempt(job, owner, entry_id)

    def read_job(self, fields: dict) -> Job | None:
        try:
            job = Job.model_validate_json(fields.get("job", ""))
        except ValidationError:
            return None
        return job if job.stage == self.steps.stage else None

    async def attempt(self, job: Job, owner: str, entry_id: str) -> None:
        await self.announce(job, entry_id)
        work = asyncio.create_task(self.work(job, owner, entry_id))
        keeper = asyncio.create_task(
            self.keep_claim(job, owner, entry_id, work)
        )
        try:
            await work
        except asyncio.CancelledError:
            if asyncio.current_task().cancelling():
                raise  # we are being stopped, not just the job
            log.warning("%s: taken over by another worker", job.task_id)
        except Exception as error:
            # Left pending on purpose: it is reclaimed after idle_ms, up to
            # max_attempts.
            log.exception("%s %s failed", job.task_id, job.stage)
            await self.note_failure(job, error)
        finally:
            keeper.cancel()
            await self.show(NO_JOB)

    async def work(self, job: Job, owner: str, entry_id: str) -> None:
        try:
            outcome = await self.steps.run(job, owner)
        except RateLimited as limit:
            log.warning("%s: %s", job.task_id, limit)
            wait = max(1, int(limit.retry_after * 1000))
            await self.store.redis.set(self.cooldown, "1", px=wait)
            pause = limit.retry_after, "rate_limited"
        except OverBudget as over:
            log.warning("%s: %s", job.task_id, over)
            if over.final:
                failed = Result(passed=False, detail=str(over))
                outcome = Outcome(failed, "needs_human")
                await self.save(job, owner, entry_id, outcome)
                return
            pause = BUDGET_RETRY, "budget_paused"
        else:
            await self.save(job, owner, entry_id, outcome)
            return
        if await self.store.defer(job, owner, entry_id, *pause):
            await self.emit(pause[1], job)

    async def save(
        self, job: Job, owner: str, entry_id: str, outcome: Outcome
    ) -> None:
        crash_point("before_save")
        saved = await self.store.finish(job, owner, outcome)
        crash_point("after_save")
        if not saved:
            log.warning("%s: ownership lost, result discarded", job.task_id)
            return  # the new owner acknowledges
        log.info("%s %s -> %s", job.task_id, job.stage, outcome.status)
        to = outcome.follow_up.stage if outcome.follow_up else ""
        await self.emit("finished", job, status=outcome.status, to=to)
        await self.store.ack(job.stage, entry_id)

    async def give_up(self, job: Job, owner: str, entry_id: str) -> None:
        task = await self.store.task(job.task_id)
        reason = task.get("error") or "the worker stopped each time"
        detail = f"attempt limit reached; last problem: {reason}"
        outcome = Outcome(Result(passed=False, detail=detail), "needs_human")
        await self.save(job, owner, entry_id, outcome)

    async def note_failure(self, job: Job, error: Exception) -> None:
        reason = f"{type(error).__name__}: {error}"[-1000:]
        key = self.store.task_key(job.task_id)
        await self.store.redis.hset(key, "error", reason)
        await self.emit("failed", job)

    # ---- telling others

    async def announce(self, job: Job, entry_id: str) -> None:
        await self.show(
            {
                "task": job.task_id,
                "entry": entry_id,
                "stage": job.stage,
                "job": job.model_dump_json(),
                "started": str(time.time()),
            }
        )
        await self.emit("claimed", job)

    async def show(self, current: dict[str, str]) -> None:
        self.current = dict(current)
        await self.store.redis.hset(self.key, mapping=self.current)

    async def emit(self, kind: str, job: Job, **more: str) -> None:
        await self.store.emit(
            kind, agent=self.id, stage=job.stage, task=job.task_id, **more
        )

    async def keep_claim(
        self, job: Job, owner: str, entry_id: str, work: asyncio.Task
    ) -> None:
        """Tell others the job is in hand; stop it if it no longer is."""
        while True:
            await asyncio.sleep(self.settings.idle_ms / 3000)
            try:
                ours = await self.store.touch(job, owner, self.id, entry_id)
            except RedisError as error:
                log.warning("%s: claim not renewed: %s", job.task_id, error)
                continue
            if not ours:
                work.cancel()
                return
