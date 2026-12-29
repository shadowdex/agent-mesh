import asyncio
import logging
import os
import signal
import socket
import subprocess
import sys
import time
import uuid

from pydantic import ValidationError

from . import repo
from .config import Settings, worker_config
from .models import Job, Result
from .providers import RateLimited, make_provider
from .store import Store

log = logging.getLogger("swarm")
ROLE_STAGE = {"developer": "develop", "reviewer": "review"}


def crash_point(name: str) -> None:
    """Die abruptly, as a killed process would. Used by the recovery tests."""
    if os.environ.get("SWARM_CRASH_AT") == name:
        os._exit(17)


class Worker:
    def __init__(self, role: str, settings: Settings):
        config = worker_config(role)
        self.role = role
        self.stage = ROLE_STAGE[role]
        self.settings = settings
        self.store = Store(settings)
        self.model = config["provider"]
        self.auth = config["auth"]
        self.provider = make_provider(self.model, self.auth)
        self.id = os.environ.get("SWARM_AGENT_ID") or (
            f"{role}-{socket.gethostname().split('.')[0]}-{uuid.uuid4().hex[:6]}"
        )
        self.stopping = asyncio.Event()
        self.current = ""
        # What the supervisor needs to requeue the job if it stops this worker.
        self.claimed = {"entry": "", "stage": "", "job": "", "started": ""}

    async def heartbeat(self) -> None:
        redis, key = self.store.redis, self.store.key("agent", self.id)
        ttl = max(3, self.settings.idle_ms // 1000)
        while True:
            await redis.sadd(self.store.key("agents"), self.id)
            await redis.hset(
                key,
                mapping={
                    "role": self.role,
                    "model": self.model,
                    "auth": self.auth,
                    "task": self.current,
                    **self.claimed,
                },
            )
            await redis.expire(key, 3600)
            await redis.set(f"{key}:heartbeat", "1", ex=ttl)
            await asyncio.sleep(1)

    async def keep_claim(self, job: Job, owner: str, entry_id: str) -> None:
        while True:
            await asyncio.sleep(self.settings.idle_ms / 3000)
            await self.store.touch(job, owner, self.id, entry_id)

    async def run(self) -> None:
        await self.store.ensure_groups()
        # On SIGTERM, finish the current job, then leave.
        asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, self.stopping.set)
        beat = asyncio.create_task(self.heartbeat())
        cooldown = self.store.key("cooldown", self.model)
        log.info("%s ready", self.id)
        try:
            while not self.stopping.is_set():
                if beat.done():
                    beat.result()  # surface a failed heartbeat
                await self.store.promote_due()
                # Set by the supervisor while the swarm is over its resource budget.
                if await self.store.redis.exists(self.store.key("throttle")):
                    await asyncio.sleep(0.5)
                    continue
                # A rate limit applies to the account, so every worker on it waits.
                if self.model != "mock" and await self.store.redis.exists(cooldown):
                    await asyncio.sleep(1)
                    continue
                entry = await self.store.claim(self.stage, self.id)
                if entry:
                    await self.handle(*entry)
        finally:
            beat.cancel()

        key = self.store.key("agent", self.id)
        await self.store.redis.delete(key, f"{key}:heartbeat")
        await self.store.redis.srem(self.store.key("agents"), self.id)
        log.info("%s stopped", self.id)

    async def handle(self, entry_id: str, fields: dict) -> None:
        try:
            job = Job.model_validate_json(fields.get("job", ""))
            if job.stage != self.stage:
                raise ValueError("wrong stage")
        except (ValidationError, ValueError):
            log.error("dropping malformed job %s", entry_id)
            await self.store.redis.xadd(self.store.key("tasks", "dead"), {"entry": entry_id, **fields})
            await self.store.ack(self.stage, entry_id)
            return

        owner = f"{self.id}:{uuid.uuid4().hex}"
        attempt = await self.store.begin(job, owner)
        if attempt <= 0:
            log.info("%s %s already handled, acknowledging", job.task_id, job.stage)
            await self.store.ack(self.stage, entry_id)
            return
        if attempt > self.settings.max_attempts:
            failed = Result(commit="", passed=False, detail="attempt limit reached")
            await self.store.finish(job, owner, failed, "needs_human", None)
            await self.store.ack(self.stage, entry_id)
            return

        self.current = job.task_id
        self.claimed = {
            "entry": entry_id,
            "stage": job.stage,
            "job": job.model_dump_json(),
            "started": str(time.time()),
        }
        await self.store.redis.hset(
            self.store.key("agent", self.id), mapping={"task": job.task_id, **self.claimed}
        )
        await self.store.redis.hset(
            self.store.task_key(job.task_id), "status", f"{job.stage}ing"
        )
        await self.store.emit("claimed", agent=self.id, stage=job.stage, task=job.task_id)
        keeper = asyncio.create_task(self.keep_claim(job, owner, entry_id))
        try:
            task = await self.store.task(job.task_id)
            if job.stage == "develop":
                result, status, follow_up = await self.develop(job, task)
            else:
                result, status, follow_up = await self.review(job, task)
            crash_point("before_save")
            saved = await self.store.finish(job, owner, result, status, follow_up)
            crash_point("after_save")
            if saved:
                log.info("%s %s -> %s", job.task_id, job.stage, status)
                await self.record_usage(result)
                await self.store.emit(
                    "finished",
                    agent=self.id,
                    stage=job.stage,
                    task=job.task_id,
                    status=status,
                    to=follow_up.stage if follow_up else "",
                )
            else:
                log.warning("%s: ownership lost, result discarded", job.task_id)
                return  # the new owner acknowledges
            await self.store.ack(self.stage, entry_id)
        except RateLimited as limit:
            log.warning("%s: %s", job.task_id, limit)
            await self.store.redis.set(
                self.store.key("cooldown", self.model), "1", px=max(1, int(limit.retry_after * 1000))
            )
            await self.store.defer(job, owner, entry_id, limit.retry_after)
            await self.store.emit("rate_limited", agent=self.id, stage=job.stage, task=job.task_id)
        except Exception:
            # Left pending on purpose: it is reclaimed after idle_ms, up to max_attempts.
            log.exception("%s %s failed", job.task_id, job.stage)
        finally:
            keeper.cancel()
            self.current = ""
            self.claimed = dict.fromkeys(self.claimed, "")
            await self.store.redis.hset(
                self.store.key("agent", self.id), mapping={"task": "", **self.claimed}
            )

    async def record_usage(self, result: Result) -> None:
        await self.store.redis.hincrby(self.store.key("usage", self.model), "tokens", result.tokens)

    async def develop(self, job: Job, task: dict) -> tuple[Result, str, Job]:
        previous = task.get("commit") or task["base"]
        name = f"{job.task_id}-develop-{job.revision}"
        tree = await asyncio.to_thread(repo.add_worktree, self.settings, name, previous)
        usage = await self.provider.run_agent(tree, task["description"], job.revision)
        repo.git(tree, "add", "-A")
        repo.git(tree, "commit", "-q", "--allow-empty", "-m", f"{job.task_id} revision {job.revision}")
        commit = repo.git(tree, "rev-parse", "HEAD")
        # Keep the commit reachable under a stable name.
        repo.git(tree, "branch", "-f", f"task/{job.task_id}/r{job.revision}", commit)
        await self.store.redis.hset(self.store.task_key(job.task_id), "commit", commit)
        result = Result(commit=commit, tokens=usage.tokens, cost_usd=usage.cost_usd)
        return result, "awaiting_review", Job(task_id=job.task_id, stage="review", revision=job.revision)

    async def review(self, job: Job, task: dict) -> tuple[Result, str, Job | None]:
        name = f"{job.task_id}-review-{job.revision}"
        tree = await asyncio.to_thread(repo.add_worktree, self.settings, name, task["commit"])
        passed, detail = await asyncio.to_thread(run_checks, tree)
        result = Result(commit=task["commit"], passed=passed, detail=detail)
        if passed:
            return result, "approved", None
        if job.revision >= self.settings.max_revisions:
            return result, "needs_human", None
        retry = Job(task_id=job.task_id, stage="develop", revision=job.revision + 1)
        return result, "revision_requested", retry


def run_checks(tree) -> tuple[bool, str]:
    output = []
    for command in (["pytest", "-q", "-p", "no:cacheprovider"], ["ruff", "check", "--no-cache", "."]):
        try:
            done = subprocess.run(
                [sys.executable, "-m", *command],
                cwd=tree,
                env=repo.clean_env(),
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return False, f"{command[0]} timed out"
        output.append(done.stdout[-1000:] + done.stderr[-500:])
        if done.returncode:
            return False, "\n".join(output)
    return True, "\n".join(output)
