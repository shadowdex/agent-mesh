"""Starts and retires worker processes within count and resource limits."""

import asyncio
import hashlib
import json
import logging
import signal
import subprocess
import sys
import time
import uuid
from contextlib import suppress
from dataclasses import dataclass

from redis.exceptions import (
    AuthenticationError,
    BusyLoadingError,
    RedisError,
    ResponseError,
)
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import TimeoutError as RedisTimeoutError

from .config import (
    ROOT,
    Settings,
    config_path,
    env_path,
    load_config,
    reload_dotenv,
    worker_env,
)
from .limits import Meter, is_draining, over_hard, plan, read_limits
from .models import Job
from .processes import kill_tree, stop_orphans
from .roles import stage_of
from .store import Store, group_of

log = logging.getLogger("swarm")
UNREACHABLE = (RedisConnectionError, RedisTimeoutError, BusyLoadingError)
QUICK = 5  # seconds; a worker failing sooner never really started
SHUTDOWN = 110  # seconds for running jobs; below the service's own limit


@dataclass(eq=False)
class Running:
    """A worker process we started."""

    role: str
    id: str
    process: subprocess.Popen
    config: str
    started: float
    retiring: bool = False
    idle_since: float | None = None


def stamp() -> tuple:
    """Changes whenever swarm.toml or .env is written."""
    paths = config_path(), env_path()
    return tuple(p.stat().st_mtime_ns if p.is_file() else 0 for p in paths)


def fingerprint(role: str) -> str:
    """Everything a worker reads at startup. Kept in memory: it has secrets."""
    config = load_config()
    seen = [
        config["workers"][role],
        config["budget"],
        config["checks"],
        config.get("grants"),
        worker_env(role),
    ]
    text = json.dumps(seen, sort_keys=True)
    return hashlib.sha256(text.encode()).hexdigest()


async def pause(stop: asyncio.Event, seconds: float) -> None:
    """Sleep, unless told to stop first."""
    with suppress(TimeoutError):
        await asyncio.wait_for(stop.wait(), seconds)


async def wait_for_redis(
    store: Store, stop: asyncio.Event, seconds: float = 3
) -> bool:
    """Redis may come up well after us. False if told to stop first."""
    waiting = False
    while not stop.is_set():
        try:
            await store.redis.ping()
            return True
        except AuthenticationError:
            raise SystemExit("Redis refused the password in .env") from None
        except UNREACHABLE:
            if not waiting:
                log.warning("waiting for Redis (run: docker compose up -d)")
            waiting = True
            await pause(stop, seconds)
    return False


async def forget_dead_agents(store: Store) -> None:
    """Drop workers that did not survive a restart; their jobs are reclaimed."""
    for agent_id in await store.redis.smembers(store.key("agents")):
        if not await store.is_alive(agent_id):
            await store.forget_agent(agent_id)


async def stop_and_requeue(
    store: Store, agent_id: str, process: subprocess.Popen
) -> bool:
    """Kill a worker and all it started, then put its job back in the queue."""
    kill_tree(process.pid)
    await asyncio.to_thread(process.wait)
    data = await store.redis.hgetall(store.key("agent", agent_id))
    requeued = False
    if data.get("job"):
        job = Job.model_validate_json(data["job"])
        requeued = await store.requeue(job, agent_id, data["entry"])
        if requeued:
            await store.emit(
                "requeued", agent=agent_id, stage=job.stage, task=job.task_id
            )
    await store.forget_agent(agent_id)
    return requeued


class Supervisor:
    def __init__(self, settings: Settings, interval: float, meter: Meter):
        self.settings, self.interval, self.meter = settings, interval, meter
        self.store = Store(settings)
        self.stop = asyncio.Event()
        self.seen = stamp()
        self.limits, self.bounds = read_limits()
        for role in self.bounds:
            fingerprint(role)  # refuses a role no worker could start with
        self.usable = True  # whether the files on disk can start a worker
        self.ready = False  # whether this Redis connection was prepared
        self.gone: list[str] = []  # exited, but still registered in Redis
        self.workers: list[Running] = []
        self.cpu = self.memory = 0.0
        self.draining = False
        self.hard_count = self.quick_exits = self.requeued = 0

    async def run(self) -> None:
        loop = asyncio.get_running_loop()
        loop.add_signal_handler(signal.SIGTERM, self.stop.set)
        stop_orphans(self.settings.prefix)
        try:
            while not self.stop.is_set():
                try:
                    await self.prepare()
                    await self.tick()
                except UNREACHABLE:
                    self.ready = False
                    await wait_for_redis(self.store, self.stop)
                await pause(self.stop, self.interval)
        finally:
            await self.shut_down()

    async def prepare(self) -> None:
        """On a new connection. Redis may have lost everything meanwhile."""
        if self.ready or not self.usable:
            return
        try:
            await self.store.ensure_groups()
        except (OSError, ValueError, KeyError) as error:
            # Broken files; tick() notices, and we return once they are fixed.
            log.warning("queues not prepared: %s", error)
            return
        await forget_dead_agents(self.store)
        self.ready = True

    async def tick(self) -> None:
        self.reap()
        while self.gone:  # a crashed worker could not unregister itself
            await self.store.forget_agent(self.gone[-1])
            self.gone.pop()
        if stamp() != self.seen:
            await self.reload()
        self.cpu, self.memory = self.meter.sample()
        usage = self.cpu, self.memory
        self.draining = is_draining(self.limits, self.draining, *usage)
        agents = {
            w.id: await self.store.redis.hgetall(self.store.key("agent", w.id))
            for w in self.workers
        }
        # Includes retiring workers: one can claim a job just before it is
        # told to stop.
        busy = [w for w in self.workers if agents[w.id].get("task")]
        await self.throttle(busy)
        # Workers do this too, but there may be none.
        await self.store.promote_due()
        if not await self.enforce_hard_limit(busy, agents):
            await self.scale(busy)
        await self.publish()

    # ---- processes

    def start(self, role: str) -> None:
        agent_id = f"{role}-{uuid.uuid4().hex[:6]}"
        config = fingerprint(role)  # may fail, so before starting anything
        env = worker_env(role) | {
            "SWARM_AGENT_ID": agent_id,
            "SWARM_SUPERVISED": self.settings.prefix,
        }
        process = subprocess.Popen(
            [sys.executable, "-m", "swarm", "worker", role],
            cwd=ROOT,
            env=env,
            # Ctrl-C reaches only the supervisor, which then drains them.
            start_new_session=True,
        )
        started = time.monotonic()
        worker = Running(role, agent_id, process, config, started)
        self.workers.append(worker)
        log.info("started %s", agent_id)

    def retire(self, worker: Running, reason: str) -> None:
        """Let a worker finish its job and leave."""
        log.info("retiring %s: %s", worker.id, reason)
        worker.retiring = True
        worker.process.terminate()

    def reap(self) -> None:
        """Forget workers that exited. Give up if they cannot even start."""
        for worker in list(self.workers):
            code = worker.process.poll()
            if code is None:
                continue
            self.workers.remove(worker)
            self.gone.append(worker.id)
            log.info("%s exited with %s", worker.id, code)
            # One told to stop may die before it can handle the signal.
            failed = code != 0 and not worker.retiring
            quick = time.monotonic() - worker.started < QUICK
            self.quick_exits = self.quick_exits + 1 if failed and quick else 0
        if self.quick_exits >= 3:
            raise SystemExit("workers keep failing at startup, see above")

    async def shut_down(self) -> None:
        log.info("stopping: waiting for running jobs to finish")
        for worker in self.workers:
            worker.process.terminate()
        deadline = time.monotonic() + SHUTDOWN
        for worker in self.workers:
            left = max(0.1, deadline - time.monotonic())
            try:
                await asyncio.to_thread(worker.process.wait, left)
            except subprocess.TimeoutExpired:
                log.warning("%s is still busy: stopping it", worker.id)
                with suppress(RedisError):  # killed first, in any case
                    await stop_and_requeue(
                        self.store, worker.id, worker.process
                    )
        with suppress(RedisError):
            await self.store.redis.delete(
                self.store.key("throttle"), self.store.key("supervisor")
            )

    # ---- configuration

    async def reload(self) -> None:
        """Apply edits to swarm.toml and .env, unless they are not valid."""
        newest = stamp()
        try:
            reload_dotenv()
            limits, bounds = read_limits()
            await self.store.ensure_groups()  # queues for new roles
            current = {role: fingerprint(role) for role in bounds}
        except (OSError, ValueError, KeyError) as error:
            log.warning("configuration change ignored: %s", error)
            self.usable, self.seen = False, newest
            return
        # Only now: if Redis was unreachable, the next tick tries again.
        self.usable, self.seen = True, newest
        self.limits, self.bounds = limits, bounds
        for worker in self.workers:
            # Their replacements read the new files.
            changed = worker.config != current.get(worker.role)
            if changed and not worker.retiring:
                self.retire(worker, "configuration changed")

    # ---- resources

    @property
    def ttl(self) -> int:
        """How long our keys outlive us, in seconds. Redis rejects 0."""
        return max(2, round(self.interval * 3))

    async def throttle(self, busy: list[Running]) -> None:
        """Pause handout only while a job runs, so work can never stall."""
        key = self.store.key("throttle")
        if self.draining and busy:
            await self.store.redis.set(key, "1", ex=self.ttl)
        else:
            await self.store.redis.delete(key)

    async def enforce_hard_limit(
        self, busy: list[Running], agents: dict[str, dict]
    ) -> bool:
        """Stop the newest job after too long over the limit."""
        over = over_hard(self.limits, self.cpu, self.memory)
        self.hard_count = self.hard_count + 1 if over else 0
        # Never the only job: it would just be restarted and stopped again.
        if (
            self.limits.on_hard_limit != "requeue_newest"
            or self.hard_count < self.limits.hard_samples
            or len(busy) < 2
        ):
            return False
        victim = max(
            busy, key=lambda w: float(agents[w.id].get("started") or 0)
        )
        log.warning("hard limit: stopping %s", victim.id)
        self.workers.remove(victim)
        self.requeued += await stop_and_requeue(
            self.store, victim.id, victim.process
        )
        self.hard_count = 0
        return True

    # ---- scaling

    async def count_jobs(self, role: str) -> int:
        """Jobs waiting for a role or being worked on."""
        stage = stage_of(role)
        try:
            groups = await self.store.redis.xinfo_groups(
                self.store.stream(stage)
            )
        except ResponseError:  # Redis was emptied while we ran
            self.ready = False
            return 0
        mine = [g for g in groups if g["name"] == group_of(stage)]
        return sum((g.get("lag") or 0) + g["pending"] for g in mine)

    async def scale(self, busy: list[Running]) -> None:
        active = [w for w in self.workers if not w.retiring]
        running = {r: sum(w.role == r for w in active) for r in self.bounds}
        jobs = {role: await self.count_jobs(role) for role in self.bounds}
        role, spare = plan(
            self.limits, self.bounds, running, jobs, self.draining, bool(busy)
        )
        # Retiring workers still take up room.
        room = len(self.workers) < self.limits.max_workers
        if role and room and self.usable:
            try:
                self.start(role)
            except (OSError, ValueError, KeyError) as error:
                # The files changed just now; the next tick reloads them.
                log.warning("could not start %s: %s", role, error)
        if len(active) > self.limits.max_workers:
            self.retire_extra(active, spare)
        else:
            self.retire_idle([w for w in active if w not in busy], spare)
        for worker in busy:
            worker.idle_since = None

    def retire_extra(self, active: list[Running], spare: list[str]) -> None:
        """The maximum was lowered: retire one, once its job is done."""
        extra = [worker for worker in active if worker.role in spare]
        if extra:
            newest = max(extra, key=lambda worker: worker.started)
            self.retire(newest, "over the maximum")

    def retire_idle(self, idle: list[Running], spare: list[str]) -> None:
        """Retire at most one worker its role can do without."""
        now = time.monotonic()
        newest_first = self.limits.retire_order == "newest"
        for worker in sorted(
            idle, key=lambda w: w.started, reverse=newest_first
        ):
            if worker.role not in spare:
                worker.idle_since = None
                continue
            worker.idle_since = worker.idle_since or now
            waited = now - worker.idle_since
            if self.draining or waited >= self.limits.idle_retire_seconds:
                self.retire(worker, "not needed")
                return

    async def publish(self) -> None:
        """What the dashboard shows about us."""
        limits, key = self.limits, self.store.key("supervisor")

        def usage(now: float, soft: float, hard: float) -> str:
            return f"{now:.1f}% (soft {soft:g}, hard {hard:g})"

        state = {
            "workers": f"{len(self.workers)} / {limits.max_workers}",
            "cpu": usage(
                self.cpu, limits.soft_cpu_percent, limits.hard_cpu_percent
            ),
            "memory": usage(
                self.memory,
                limits.soft_memory_percent,
                limits.hard_memory_percent,
            ),
            "state": "draining" if self.draining else "normal",
            "jobs_requeued": self.requeued,
        }
        await self.store.redis.hset(key, mapping=state)
        await self.store.redis.expire(key, self.ttl)


async def run(
    settings: Settings, interval: float = 2.0, meter: Meter | None = None
) -> None:
    try:
        supervisor = Supervisor(settings, interval, meter or Meter())
    except KeyError as error:
        raise SystemExit(f"swarm.toml: {error} is missing") from None
    except ValueError as error:
        raise SystemExit(str(error)) from None
    await supervisor.run()
