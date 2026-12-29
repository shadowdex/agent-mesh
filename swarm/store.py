"""All Redis access. State changes that must not be split are Lua scripts."""

import json
import time

from redis.asyncio import Redis
from redis.exceptions import ResponseError

from .config import Settings
from .models import Job, Result

GROUPS = {"develop": "developers", "review": "reviewers"}

# KEYS: task. ARGV: done field, owner token.
BEGIN = """
if redis.call('EXISTS', KEYS[1]) == 0 then return -1 end
if redis.call('HEXISTS', KEYS[1], ARGV[1]) == 1 then return 0 end
redis.call('HSET', KEYS[1], 'owner', ARGV[2])
return redis.call('HINCRBY', KEYS[1], 'attempts', 1)
"""

# Save a result and enqueue the follow-up together, only if we still own the task.
# KEYS: task, follow-up stream. ARGV: owner, done field, result, status, follow-up job or '', role field, agent id.
FINISH = """
if redis.call('HGET', KEYS[1], 'owner') ~= ARGV[1] then return 0 end
if redis.call('HEXISTS', KEYS[1], ARGV[2]) == 1 then return 0 end
redis.call('HSET', KEYS[1], ARGV[2], ARGV[3], 'status', ARGV[4], 'result', ARGV[3], 'attempts', 0)
redis.call('HSET', KEYS[1], ARGV[6], ARGV[7])
if ARGV[5] ~= '' then redis.call('XADD', KEYS[2], '*', 'job', ARGV[5]) end
return 1
"""

# Reset the idle time of our own entry, unless another worker has taken the task.
# KEYS: task, stream. ARGV: owner, group, consumer, entry id.
TOUCH = """
if redis.call('HGET', KEYS[1], 'owner') ~= ARGV[1] then return 0 end
redis.call('XCLAIM', KEYS[2], ARGV[2], ARGV[3], 0, ARGV[4], 'JUSTID')
return 1
"""

# Park a rate-limited job and give the attempt back.
# KEYS: task, scheduled set, stream. ARGV: owner, due time, member, group, entry id.
DEFER = """
if redis.call('HGET', KEYS[1], 'owner') ~= ARGV[1] then return 0 end
redis.call('ZADD', KEYS[2], ARGV[2], ARGV[3])
redis.call('HINCRBY', KEYS[1], 'attempts', -1)
redis.call('HSET', KEYS[1], 'status', 'rate_limited')
redis.call('XACK', KEYS[3], ARGV[4], ARGV[5])
return 1
"""

# Put back the job of a worker that was stopped, without costing an attempt.
# KEYS: task, stream. ARGV: agent id, done field, job, group, entry id.
REQUEUE = """
local owner = redis.call('HGET', KEYS[1], 'owner') or ''
if string.sub(owner, 1, #ARGV[1] + 1) ~= ARGV[1] .. ':' then return 0 end
if redis.call('HEXISTS', KEYS[1], ARGV[2]) == 1 then return 0 end
redis.call('XADD', KEYS[2], '*', 'job', ARGV[3])
redis.call('HINCRBY', KEYS[1], 'attempts', -1)
redis.call('HSET', KEYS[1], 'status', 'queued', 'owner', '')
redis.call('XACK', KEYS[2], ARGV[4], ARGV[5])
return 1
"""

# KEYS: scheduled set. ARGV: now.
PROMOTE = """
local due = redis.call('ZRANGEBYSCORE', KEYS[1], '-inf', ARGV[1], 'LIMIT', 0, 10)
for _, member in ipairs(due) do
  local item = cjson.decode(member)
  redis.call('XADD', item.stream, '*', 'job', item.job)
  redis.call('ZREM', KEYS[1], member)
end
return #due
"""


class Store:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.redis = Redis.from_url(settings.redis_url, decode_responses=True)

    def key(self, *parts: str) -> str:
        return ":".join((self.settings.prefix, *parts))

    def stream(self, stage: str) -> str:
        return self.key("tasks", stage)

    def task_key(self, task_id: str) -> str:
        return self.key("task", task_id)

    async def ensure_groups(self) -> None:
        for stage, group in GROUPS.items():
            try:
                await self.redis.xgroup_create(self.stream(stage), group, id="0", mkstream=True)
            except ResponseError as error:
                if "BUSYGROUP" not in str(error):
                    raise

    async def submit(self, task_id: str, description: str, base: str) -> None:
        job = Job(task_id=task_id, stage="develop", revision=0)
        await self.ensure_groups()
        async with self.redis.pipeline(transaction=True) as pipe:
            pipe.hset(
                self.task_key(task_id),
                mapping={"description": description, "base": base, "status": "queued", "attempts": 0},
            )
            pipe.sadd(self.key("tasks"), task_id)
            pipe.xadd(self.stream("develop"), {"job": job.model_dump_json()})
            await pipe.execute()

    async def task(self, task_id: str) -> dict:
        return await self.redis.hgetall(self.task_key(task_id))

    @staticmethod
    def done_field(job: Job) -> str:
        return f"done:{job.stage}:{job.revision}"

    async def begin(self, job: Job, owner: str) -> int:
        """Attempt number, 0 if already done, -1 if the task does not exist."""
        return await self.redis.eval(BEGIN, 1, self.task_key(job.task_id), self.done_field(job), owner)

    async def finish(
        self, job: Job, owner: str, result: Result, status: str, follow_up: Job | None
    ) -> bool:
        return bool(
            await self.redis.eval(
                FINISH,
                2,
                self.task_key(job.task_id),
                self.stream(follow_up.stage if follow_up else job.stage),
                owner,
                self.done_field(job),
                result.model_dump_json(),
                status,
                follow_up.model_dump_json() if follow_up else "",
                "developer" if job.stage == "develop" else "reviewer",
                owner.split(":")[0],
            )
        )

    async def touch(self, job: Job, owner: str, consumer: str, entry_id: str) -> bool:
        return bool(
            await self.redis.eval(
                TOUCH,
                2,
                self.task_key(job.task_id),
                self.stream(job.stage),
                owner,
                GROUPS[job.stage],
                consumer,
                entry_id,
            )
        )

    async def defer(self, job: Job, owner: str, entry_id: str, delay: float) -> bool:
        stream = self.stream(job.stage)
        member = json.dumps({"stream": stream, "job": job.model_dump_json()})
        return bool(
            await self.redis.eval(
                DEFER,
                3,
                self.task_key(job.task_id),
                self.key("tasks", "scheduled"),
                stream,
                owner,
                time.time() + delay,
                member,
                GROUPS[job.stage],
                entry_id,
            )
        )

    async def requeue(self, job: Job, agent_id: str, entry_id: str) -> bool:
        """Only call once the worker is dead, so its state can no longer change."""
        return bool(
            await self.redis.eval(
                REQUEUE,
                2,
                self.task_key(job.task_id),
                self.stream(job.stage),
                agent_id,
                self.done_field(job),
                job.model_dump_json(),
                GROUPS[job.stage],
                entry_id,
            )
        )

    async def emit(self, kind: str, **fields: str) -> None:
        """Recent activity, for the dashboard only. Nothing depends on it."""
        await self.redis.xadd(
            self.key("activity"), {"kind": kind, **fields}, maxlen=200, approximate=True
        )

    async def promote_due(self) -> int:
        return await self.redis.eval(PROMOTE, 1, self.key("tasks", "scheduled"), time.time())

    async def claim(self, stage: str, consumer: str, block_ms: int = 500) -> tuple[str, dict] | None:
        """Take over an abandoned job first, otherwise read a new one."""
        stream, group = self.stream(stage), GROUPS[stage]
        claimed = await self.redis.xautoclaim(
            stream, group, consumer, min_idle_time=self.settings.idle_ms, start_id="0-0", count=1
        )
        if claimed[1]:
            return claimed[1][0]
        new = await self.redis.xreadgroup(group, consumer, {stream: ">"}, count=1, block=block_ms)
        if not new:
            return None
        return new[0][1][0]

    async def ack(self, stage: str, entry_id: str) -> None:
        await self.redis.xack(self.stream(stage), GROUPS[stage], entry_id)
