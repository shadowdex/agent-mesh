import asyncio
import logging
import os
import signal
import socket
import time
import uuid

from pydantic import ValidationError

from . import repo
from .config import API_KEY_ENV, Settings, load_config, worker_config
from .models import Job, Result
from .providers import RateLimited, Request, Usage, make_provider
from .roles import (
    ACTIVE,
    STAGES,
    develop_prompt,
    parse_json,
    security_prompt,
    triage_prompt,
)
from .store import Store

log = logging.getLogger("swarm")
BUDGET_RETRY = 3600


def crash_point(name: str) -> None:
    """Die abruptly, as a killed process would. Used by the recovery tests."""
    if os.environ.get("SWARM_CRASH_AT") == name:
        os._exit(17)


class OverBudget(Exception):
    def __init__(self, reason: str, final: bool = False):
        super().__init__(reason)
        self.final = final  # final: this task is over, not just today


class Worker:
    def __init__(self, role: str, settings: Settings):
        config = worker_config(role)
        self.role = role
        self.stage = STAGES[role]
        self.settings = settings
        self.store = Store(settings)
        self.config = config
        self.model = config["provider"]
        self.auth = config["auth"]
        self.budget = load_config()["budget"]
        self.checks = load_config()["checks"]["commands"]
        # The reviewer only runs checks, so it needs no model.
        self.provider = None if role == "reviewer" else make_provider(self.model, self.auth)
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
            failed = Result(passed=False, detail="attempt limit reached")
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
        await self.store.redis.hset(self.store.task_key(job.task_id), "status", ACTIVE[job.stage])
        await self.store.emit("claimed", agent=self.id, stage=job.stage, task=job.task_id)
        keeper = asyncio.create_task(self.keep_claim(job, owner, entry_id))
        try:
            task = await self.store.task(job.task_id)
            step = {
                "triage": self.triage,
                "develop": self.develop,
                "review": self.review,
                "security": self.security,
            }[job.stage]
            try:
                result, status, follow_up = await step(job, task)
            except OverBudget as over:
                if not over.final:
                    log.warning("%s: %s", job.task_id, over)
                    await self.store.defer(job, owner, entry_id, BUDGET_RETRY, "budget_paused")
                    return
                result, status, follow_up = Result(passed=False, detail=str(over)), "needs_human", None
            crash_point("before_save")
            saved = await self.store.finish(job, owner, result, status, follow_up)
            crash_point("after_save")
            if not saved:
                log.warning("%s: ownership lost, result discarded", job.task_id)
                return  # the new owner acknowledges
            log.info("%s %s -> %s", job.task_id, job.stage, status)
            await self.store.emit(
                "finished",
                agent=self.id,
                stage=job.stage,
                task=job.task_id,
                status=status,
                to=follow_up.stage if follow_up else "",
            )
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

    async def ask(self, job: Job, task: dict, tree, prompt: str, readonly: bool) -> Usage:
        """One model call, within budget, with the opt-in API key fallback."""
        cost, calls = await self.store.spent_today()
        if float(task.get("cost", 0)) >= self.budget["max_task_cost_usd"]:
            raise OverBudget("task cost limit reached", final=True)
        if cost >= self.budget["max_daily_cost_usd"] or calls >= self.budget["max_daily_model_calls"]:
            raise OverBudget("daily budget reached")
        request = Request(
            role=self.role,
            prompt=prompt,
            tree=tree,
            auth=self.auth,
            revision=job.revision,
            readonly=readonly,
            timeout=self.budget["job_timeout_seconds"],
            max_cost_usd=self.budget["max_task_cost_usd"],
        )
        try:
            usage = await self.provider.run(request)
        except RateLimited:
            key = API_KEY_ENV.get(self.model)
            fallback = self.config.get("fallback_to_api_key") and self.auth == "subscription"
            if not fallback or (self.model != "mock" and not os.environ.get(key or "")):
                raise
            log.warning("%s: subscription limit, using the API key", job.task_id)
            request.auth = "api_key"
            usage = await self.provider.run(request)
        await self.store.record_call(job.task_id, self.model, usage.tokens, usage.cost_usd)
        return usage

    def allowed(self, role: str) -> bool:
        return role in self.config.get("next", []) and role in load_config()["workers"]

    async def worktree(self, job: Job, task: dict, commit: str):
        name = f"{job.task_id}-{job.stage}-{job.revision}"
        project = task.get("project", "")
        return await asyncio.to_thread(repo.add_worktree, self.settings, name, commit, project)

    async def keep_facts(self, job: Job, answer: dict) -> None:
        for fact in (answer.get("facts") or [])[:5]:
            if isinstance(fact, dict) and fact.get("name") and fact.get("value"):
                await self.store.remember(str(fact["name"]), str(fact["value"]), job.task_id)

    async def triage(self, job: Job, task: dict):
        tree = await self.worktree(job, task, task["base"])
        prompt = triage_prompt(task["description"], await self.store.memory_context())
        usage = await self.ask(job, task, tree, prompt, readonly=True)
        answer = parse_json(usage.text)
        result = Result(detail=usage.text[-4000:], tokens=usage.tokens, cost_usd=usage.cost_usd)
        if answer.get("next") != "developer" or not self.allowed("developer"):
            return result, "needs_human", None
        await self.keep_facts(job, answer)
        await self.store.redis.hset(
            self.store.task_key(job.task_id),
            mapping={
                "acceptance": str(answer.get("acceptance", ""))[:4000],
                "security_review": "1" if answer.get("security_review") is True else "0",
            },
        )
        return result, "queued", Job(task_id=job.task_id, stage="develop", revision=0)

    async def develop(self, job: Job, task: dict):
        tree = await self.worktree(job, task, task.get("commit") or task["base"])
        prompt = develop_prompt(
            task["description"],
            task.get("acceptance", ""),
            task.get("feedback", ""),
            await self.store.memory_context(),
        )
        usage = await self.ask(job, task, tree, prompt, readonly=False)
        repo.git(tree, "add", "-A")
        repo.git(tree, "commit", "-q", "--allow-empty", "-m", f"{job.task_id} revision {job.revision}")
        commit = repo.git(tree, "rev-parse", "HEAD")
        # Keep the commit reachable under a stable name.
        repo.git(tree, "branch", "-f", f"task/{job.task_id}/r{job.revision}", commit)
        await self.keep_facts(job, parse_json(usage.text))
        await self.store.redis.hset(self.store.task_key(job.task_id), "commit", commit)
        result = Result(commit=commit, tokens=usage.tokens, cost_usd=usage.cost_usd)
        if not self.allowed("reviewer"):
            return result, "needs_human", None
        return result, "awaiting_review", Job(task_id=job.task_id, stage="review", revision=job.revision)

    async def revise(self, job: Job, result: Result):
        """Send failed work back to the developer, a limited number of times."""
        if job.revision >= self.settings.max_revisions or not self.allowed("developer"):
            return result, "needs_human", None
        await self.store.redis.hset(self.store.task_key(job.task_id), "feedback", result.detail[-2000:])
        retry = Job(task_id=job.task_id, stage="develop", revision=job.revision + 1)
        return result, "revision_requested", retry

    async def review(self, job: Job, task: dict):
        tree = await self.worktree(job, task, task["commit"])
        passed, detail = await asyncio.to_thread(repo.run_checks, tree, self.checks)
        result = Result(commit=task["commit"], passed=passed, detail=detail)
        path = repo.save_artifact(self.settings, job.task_id, f"checks-r{job.revision}.txt", detail)
        await self.store.redis.hset(self.store.task_key(job.task_id), "artifact:checks", path)
        if not passed:
            return await self.revise(job, result)
        if task.get("security_review") != "1":
            return result, "approved", None
        if not self.allowed("security_reviewer"):
            return result, "needs_human", None  # a required review is never skipped
        follow_up = Job(task_id=job.task_id, stage="security", revision=job.revision)
        return result, "awaiting_security", follow_up

    async def security(self, job: Job, task: dict):
        tree = await self.worktree(job, task, task["commit"])
        diff = repo.git(tree, "diff", task["base"], task["commit"])
        usage = await self.ask(job, task, tree, security_prompt(task["description"], diff), True)
        answer = parse_json(usage.text)
        result = Result(
            commit=task["commit"],
            passed=answer.get("approve") is True,
            detail=str(answer.get("reason", ""))[:4000],
            tokens=usage.tokens,
            cost_usd=usage.cost_usd,
        )
        if result.passed:
            return result, "approved", None
        if answer.get("approve") is not False:
            return result, "needs_human", None
        return await self.revise(job, result)
