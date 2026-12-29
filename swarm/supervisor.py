"""Start and retire worker processes within count and resource limits."""

import asyncio
import logging
import os
import signal
import subprocess
import sys
import time
import uuid
from typing import Literal

import psutil
from pydantic import BaseModel, Field, model_validator

from .config import ROOT, Settings, load_config, worker_env
from .models import Job
from .roles import STAGES
from .store import GROUPS, Store

log = logging.getLogger("swarm")


class Limits(BaseModel):
    max_workers: int = Field(ge=1)
    idle_retire_seconds: float = Field(ge=0)
    retire_order: Literal["newest", "oldest"]
    soft_cpu_percent: float = Field(gt=0, le=100)
    soft_memory_percent: float = Field(gt=0, le=100)
    resume_below_cpu_percent: float = Field(gt=0, le=100)
    resume_below_memory_percent: float = Field(gt=0, le=100)
    on_hard_limit: Literal["drain", "requeue_newest"]
    hard_cpu_percent: float = Field(gt=0, le=100)
    hard_memory_percent: float = Field(gt=0, le=100)
    hard_samples: int = Field(ge=1)

    @model_validator(mode="after")
    def ordered(self):
        for kind in ("cpu", "memory"):
            resume = getattr(self, f"resume_below_{kind}_percent")
            soft = getattr(self, f"soft_{kind}_percent")
            if not resume <= soft <= getattr(self, f"hard_{kind}_percent"):
                raise ValueError(f"{kind}: need resume_below <= soft <= hard")
        return self


class Bounds(BaseModel):
    min: int = Field(ge=0)
    max: int = Field(ge=1)

    @model_validator(mode="after")
    def ordered(self):
        if self.min > self.max:
            raise ValueError("min is larger than max")
        return self


def is_draining(limits: Limits, draining: bool, cpu: float, memory: float) -> bool:
    if cpu > limits.soft_cpu_percent or memory > limits.soft_memory_percent:
        return True
    calm = (
        cpu < limits.resume_below_cpu_percent and memory < limits.resume_below_memory_percent
    )
    return draining and not calm


def over_hard(limits: Limits, cpu: float, memory: float) -> bool:
    return cpu > limits.hard_cpu_percent or memory > limits.hard_memory_percent


async def stop_and_requeue(store: Store, agent_id: str, process: subprocess.Popen) -> bool:
    """Kill a worker and everything it started, then put its job back in the queue."""
    try:
        os.killpg(process.pid, signal.SIGKILL)  # each worker leads its own group
    except ProcessLookupError:
        pass
    await asyncio.to_thread(process.wait)
    key = store.key("agent", agent_id)
    data = await store.redis.hgetall(key)
    requeued = False
    if data.get("job"):
        job = Job.model_validate_json(data["job"])
        requeued = await store.requeue(job, agent_id, data["entry"])
        if requeued:
            await store.emit("requeued", agent=agent_id, stage=job.stage, task=job.task_id)
    await store.redis.delete(key, f"{key}:heartbeat")
    await store.redis.srem(store.key("agents"), agent_id)
    return requeued


def plan(
    limits: Limits,
    bounds: dict[str, Bounds],
    running: dict[str, int],
    jobs: dict[str, int],
    draining: bool,
    busy: bool = True,
) -> tuple[str | None, list[str]]:
    """Return at most one role to start, and the roles with a worker to spare."""
    if draining:  # offer every worker above the minimum; only idle ones get retired
        spare = [r for r in bounds if running[r] > bounds[r].min]
        # With nothing running, still staff a role that has jobs and no worker.
        stuck = [r for r in bounds if not busy and jobs[r] and not running[r]]
        room = sum(running.values()) < limits.max_workers
        return (stuck[0] if stuck and room else None), spare
    wanted = {r: max(b.min, min(b.max, jobs[r])) for r, b in bounds.items()}
    spare = [r for r in bounds if running[r] > wanted[r]]
    if sum(running.values()) >= limits.max_workers:
        return None, spare
    short = [r for r in bounds if running[r] < wanted[r]]
    # Roles below their minimum first, then the one with the most jobs per worker.
    short.sort(key=lambda r: (running[r] >= bounds[r].min, -jobs[r] / (running[r] + 1)))
    return (short[0] if short else None), spare


class Meter:
    """CPU and memory of this process and its descendants, as % of the machine."""

    def __init__(self):
        self.seen: dict[int, psutil.Process] = {}

    def sample(self) -> tuple[float, float]:
        me = psutil.Process()
        cpu, memory = 0.0, 0
        current = {}
        for found in [me, *me.children(recursive=True)]:
            process = self.seen.get(found.pid, found)
            try:
                cpu += process.cpu_percent()
                memory += process.memory_info().rss
            except psutil.NoSuchProcess:
                continue
            current[process.pid] = process
        self.seen = current
        return cpu / psutil.cpu_count(), 100 * memory / psutil.virtual_memory().total


async def run(settings: Settings, interval: float = 2.0, meter: Meter | None = None) -> None:
    config = load_config()
    limits = Limits(**config["limits"])
    bounds = {r: Bounds(min=c["min"], max=c["max"]) for r, c in config["workers"].items()}
    if sum(b.min for b in bounds.values()) > limits.max_workers:
        raise SystemExit("limits.max_workers is smaller than the sum of the role minimums")

    store, meter = Store(settings), meter or Meter()
    ttl = max(2, round(interval * 3))  # seconds; Redis rejects 0
    await store.ensure_groups()
    workers: list[dict] = []
    idle_since: dict[str, float] = {}
    quick_exits = 0
    draining, hard_count, requeued = False, 0, 0
    stop = asyncio.Event()
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, stop.set)

    def start(role: str) -> None:
        agent_id = f"{role}-{uuid.uuid4().hex[:6]}"
        process = subprocess.Popen(
            [sys.executable, "-m", "swarm", "worker", role],
            cwd=ROOT,
            env={**worker_env(role), "SWARM_AGENT_ID": agent_id},
            start_new_session=True,  # Ctrl-C reaches the supervisor, which drains them
        )
        workers.append({"role": role, "id": agent_id, "process": process, "at": time.monotonic()})
        log.info("started %s", agent_id)

    try:
        while not stop.is_set():
            for worker in [w for w in workers if w["process"].poll() is not None]:
                workers.remove(worker)
                failed = worker["process"].returncode != 0
                quick_exits = quick_exits + 1 if failed and time.monotonic() - worker["at"] < 5 else 0
                log.info("%s exited with %s", worker["id"], worker["process"].returncode)
            if quick_exits >= 3:
                raise SystemExit("workers keep failing at startup, see the errors above")

            active = [w for w in workers if not w.get("retiring")]
            running = {r: sum(w["role"] == r for w in active) for r in bounds}
            jobs = {}
            for role in bounds:
                stage = STAGES[role]
                info = await store.redis.xinfo_groups(store.stream(stage))
                group = next(g for g in info if g["name"] == GROUPS[stage])
                jobs[role] = (group.get("lag") or 0) + group["pending"]

            cpu, memory = meter.sample()
            draining = is_draining(limits, draining, cpu, memory)
            state = {w["id"]: await store.redis.hgetall(store.key("agent", w["id"])) for w in workers}
            # Includes retiring workers: one can claim a job just before it is told to stop.
            busy = [w for w in workers if state[w["id"]].get("task")]
            # Pause handout only while a job is running, so work can never stall for good.
            if draining and busy:
                await store.redis.set(store.key("throttle"), "1", ex=ttl)
            else:
                await store.redis.delete(store.key("throttle"))

            hard_count = hard_count + 1 if over_hard(limits, cpu, memory) else 0
            # Never stop the only running job: it would just be restarted and stopped again.
            if (
                limits.on_hard_limit == "requeue_newest"
                and hard_count >= limits.hard_samples
                and len(busy) > 1
            ):
                victim = max(busy, key=lambda w: float(state[w["id"]].get("started") or 0))
                log.warning("hard limit: stopping %s", victim["id"])
                requeued += await stop_and_requeue(store, victim["id"], victim["process"])
                workers.remove(victim)
                hard_count = 0
                continue

            role, spare = plan(limits, bounds, running, jobs, draining, bool(busy))
            if role and len(workers) < limits.max_workers:  # retiring ones count too
                start(role)
            newest_first = limits.retire_order == "newest"
            for worker in sorted(active, key=lambda w: w["at"], reverse=newest_first):
                if worker in busy or worker["role"] not in spare:
                    idle_since.pop(worker["id"], None)
                    continue
                since = idle_since.setdefault(worker["id"], time.monotonic())
                if draining or time.monotonic() - since >= limits.idle_retire_seconds:
                    log.info("retiring %s", worker["id"])
                    worker["retiring"] = True
                    worker["process"].terminate()
                    break  # one at a time

            await store.redis.hset(
                store.key("supervisor"),
                mapping={
                    "workers": f"{len(workers)} / {limits.max_workers}",
                    "cpu": f"{cpu:.1f}% (soft {limits.soft_cpu_percent:g}, hard {limits.hard_cpu_percent:g})",
                    "memory": f"{memory:.1f}% (soft {limits.soft_memory_percent:g}, hard {limits.hard_memory_percent:g})",
                    "state": "draining" if draining else "normal",
                    "jobs_requeued": requeued,
                },
            )
            await store.redis.expire(store.key("supervisor"), ttl)
            try:
                await asyncio.wait_for(stop.wait(), interval)
            except TimeoutError:
                pass
    finally:
        log.info("stopping: waiting for running jobs to finish")
        for worker in workers:
            worker["process"].terminate()
        for worker in workers:
            try:
                worker["process"].wait(timeout=120)
            except subprocess.TimeoutExpired:
                worker["process"].kill()
        await store.redis.delete(store.key("throttle"), store.key("supervisor"))
