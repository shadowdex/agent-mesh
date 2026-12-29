"""All Redis access. State changes that must not be split are in lua.py."""

import json
import re
import time

from redis.asyncio import Redis
from redis.exceptions import ResponseError

from . import lua
from .config import Settings, load_config
from .models import Job, Outcome
from .roles import active_status, agent_field, all_stages, role_of

GROUPS = {
    "triage": "triagers",
    "develop": "developers",
    "review": "reviewers",
    "security": "security-reviewers",
}
WEEK = 7 * 86400

# Enough for days of retries during a rate limit.
LONGEST_HISTORY = 1000


def group_of(stage: str) -> str:
    return GROUPS.get(stage, f"{stage}-workers")


def done_field(job: Job) -> str:
    return f"done:{job.stage}:{job.revision}"


def agent_of(owner: str) -> str:
    """The agent id inside an owner token."""
    return owner.split(":")[0]


class Store:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.redis = Redis.from_url(settings.redis_url, decode_responses=True)

    # ---- names

    def key(self, *parts: str) -> str:
        return ":".join((self.settings.prefix, *parts))

    def stream(self, stage: str) -> str:
        return self.key("tasks", stage)

    def task_key(self, task_id: str) -> str:
        return self.key("task", task_id)

    def day_key(self) -> str:
        return self.key("spend", time.strftime("%Y-%m-%d"))

    # ---- tasks

    async def ensure_groups(self) -> None:
        for stage in all_stages(load_config()["workers"]):
            try:
                await self.redis.xgroup_create(
                    self.stream(stage), group_of(stage), id="0", mkstream=True
                )
            except ResponseError as error:
                if "BUSYGROUP" not in str(error):
                    raise

    async def submit(
        self,
        task_id: str,
        description: str,
        base: str,
        stage: str,
        **extra: str,
    ) -> None:
        job = Job(task_id=task_id, stage=stage, revision=0)
        task = {
            "description": description,
            "base": base,
            "status": "queued",
            "stage": stage,
            "attempts": 0,
            "created": time.time(),
        }
        await self.ensure_groups()
        async with self.redis.pipeline(transaction=True) as pipe:
            pipe.hset(self.task_key(task_id), mapping=task | extra)
            pipe.sadd(self.key("tasks"), task_id)
            pipe.xadd(self.stream(stage), {"job": job.model_dump_json()})
            await pipe.execute()
        await self.emit("created", task=task_id, to=stage)

    async def task(self, task_id: str) -> dict:
        return await self.redis.hgetall(self.task_key(task_id))

    # ---- one job, from claim to acknowledgement

    async def claim(
        self, stage: str, consumer: str, block_ms: int = 500
    ) -> tuple[str, dict] | None:
        """Take over an abandoned job first, otherwise read a new one."""
        stream, group = self.stream(stage), group_of(stage)
        claimed = await self.redis.xautoclaim(
            stream,
            group,
            consumer,
            min_idle_time=self.settings.idle_ms,
            start_id="0-0",
            count=1,
        )
        if claimed[1]:
            return claimed[1][0]
        new = await self.redis.xreadgroup(
            group, consumer, {stream: ">"}, count=1, block=block_ms
        )
        return new[0][1][0] if new else None

    async def begin(self, job: Job, owner: str) -> int:
        """Attempt number, 0 if already done, -1 if there is no such task."""
        return await self.redis.eval(
            lua.BEGIN,
            1,
            self.task_key(job.task_id),
            done_field(job),
            owner,
            active_status(job.stage),
            job.stage,
        )

    async def touch(
        self, job: Job, owner: str, consumer: str, entry_id: str
    ) -> bool:
        touched = await self.redis.eval(
            lua.TOUCH,
            2,
            self.task_key(job.task_id),
            self.stream(job.stage),
            owner,
            group_of(job.stage),
            consumer,
            entry_id,
        )
        return bool(touched)

    async def finish(self, job: Job, owner: str, outcome: Outcome) -> bool:
        """Save everything about a step. False if someone else owns it now."""
        next_job = outcome.follow_up
        fields = outcome.fields | {
            agent_field(role_of(job.stage)): agent_of(owner),
            "stage": next_job.stage if next_job else "",
            "error": "",
        }
        saved = await self.redis.eval(
            lua.FINISH,
            2,
            self.task_key(job.task_id),
            self.stream(next_job.stage if next_job else job.stage),
            owner,
            done_field(job),
            outcome.result.model_dump_json(),
            outcome.status,
            next_job.model_dump_json() if next_job else "",
            *(part for pair in fields.items() for part in pair),
        )
        return bool(saved)

    async def defer(
        self, job: Job, owner: str, entry_id: str, delay: float, status: str
    ) -> bool:
        stream = self.stream(job.stage)
        member = {"stream": stream, "job": job.model_dump_json()}
        deferred = await self.redis.eval(
            lua.DEFER,
            3,
            self.task_key(job.task_id),
            self.key("tasks", "scheduled"),
            stream,
            owner,
            time.time() + delay,
            json.dumps(member),
            group_of(job.stage),
            entry_id,
            status,
        )
        return bool(deferred)

    async def promote_due(self) -> int:
        """Queue the deferred jobs whose time has come."""
        scheduled = self.key("tasks", "scheduled")
        return await self.redis.eval(lua.PROMOTE, 1, scheduled, time.time())

    async def requeue(self, job: Job, agent_id: str, entry_id: str) -> bool:
        """Only once the worker is dead, so its state can no longer change."""
        requeued = await self.redis.eval(
            lua.REQUEUE,
            2,
            self.task_key(job.task_id),
            self.stream(job.stage),
            agent_id,
            done_field(job),
            job.model_dump_json(),
            group_of(job.stage),
            entry_id,
        )
        return bool(requeued)

    async def ack(self, stage: str, entry_id: str) -> None:
        await self.redis.xack(self.stream(stage), group_of(stage), entry_id)

    async def bury(self, stage: str, entry_id: str, fields: dict) -> None:
        """Set aside a job nobody can read."""
        dead = self.key("tasks", "dead")
        await self.redis.xadd(dead, {"entry": entry_id, **fields})
        await self.ack(stage, entry_id)

    # ---- agents

    async def is_alive(self, agent_id: str) -> bool:
        key = self.key("agent", agent_id)
        return bool(await self.redis.exists(f"{key}:heartbeat"))

    async def forget_agent(self, agent_id: str) -> None:
        key = self.key("agent", agent_id)
        await self.redis.delete(key, f"{key}:heartbeat")
        await self.redis.srem(self.key("agents"), agent_id)

    # ---- shared memory

    async def remember(
        self, name: str, value: str, source: str, kind: str = "hypothesis"
    ) -> int:
        name = re.sub(r"[^a-z0-9-]+", "-", name.lower()).strip("-")[:64]
        if not name:
            return 0
        entry = {
            "value": value[:2000],
            "source": source,
            "kind": kind,
            "at": int(time.time()),
        }
        return await self.redis.eval(
            lua.REMEMBER,
            2,
            self.key("memory"),
            self.key("memory-versions"),
            name,
            json.dumps(entry),
            self.key("memory", name),
            kind,
        )

    async def recall(
        self, name: str, version: int | None = None
    ) -> dict | None:
        version = version or await self.redis.hget(self.key("memory"), name)
        if not version:
            return None
        raw = await self.redis.get(self.key("memory", name, str(version)))
        if not raw:
            return None
        return {"name": name, "version": int(version), **json.loads(raw)}

    async def memory(self) -> list[dict]:
        names = sorted(await self.redis.hkeys(self.key("memory")))
        found = [await self.recall(name) for name in names]
        return [entry for entry in found if entry]

    async def memory_context(self) -> str:
        """Verified facts first; the rest is labelled as unverified."""

        def rank(entry: dict) -> tuple:
            return entry["kind"] != "fact", -entry["at"]

        def line(entry: dict) -> str:
            known = "verified" if entry["kind"] == "fact" else "unverified"
            return f"[{known}] {entry['name']}: {entry['value']}"

        entries = sorted(await self.memory(), key=rank)[:20]
        return "\n".join(map(line, entries))

    # ---- spending

    async def spent_today(self) -> tuple[float, int]:
        data = await self.redis.hgetall(self.day_key())
        return float(data.get("cost", 0)), int(data.get("calls", 0))

    async def record_call(
        self, task_id: str, provider: str, tokens: int, cost: float | None
    ) -> None:
        day, usage = self.day_key(), self.key("usage", provider)
        async with self.redis.pipeline(transaction=True) as pipe:
            pipe.hincrby(day, "calls", 1)
            pipe.hincrby(usage, "tokens", tokens)
            if cost is not None:
                for key in (day, usage, self.task_key(task_id)):
                    pipe.hincrbyfloat(key, "cost", cost)
            pipe.expire(day, WEEK)
            await pipe.execute()

    # ---- activity

    async def emit(self, kind: str, **fields: str) -> None:
        """Activity and task history, for the dashboard only."""
        event = {"kind": kind, **fields}
        await self.redis.xadd(
            self.key("activity"), event, maxlen=200, approximate=True
        )
        if task := fields.get("task"):
            key = self.key("history", task)
            entry = json.dumps({"at": time.time(), **event})
            await self.redis.rpush(key, entry)
            await self.redis.ltrim(key, -LONGEST_HISTORY, -1)

    async def history(self, task_id: str) -> list[dict]:
        key = self.key("history", task_id)
        return [json.loads(e) for e in await self.redis.lrange(key, 0, -1)]
