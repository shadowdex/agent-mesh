"""How many workers may run, and how much of the machine they may use."""

from typing import Literal

import psutil
from pydantic import BaseModel, Field, model_validator

from .config import load_config
from .roles import validate_roles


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


def check_room(minimums: list[int], max_workers: int) -> None:
    """Every role must be able to run at some point, or its queue stalls."""
    needed = sum(minimums) + (0 in minimums)
    if needed > max_workers:
        raise ValueError(
            f"limits.max_workers must be at least {needed}: the role "
            "minimums, plus one if any role has a minimum of 0"
        )


def read_limits() -> tuple[Limits, dict[str, Bounds]]:
    config = load_config()
    workers = config["workers"]
    validate_roles(workers)
    limits = Limits(**config["limits"])
    bounds = {
        role: Bounds(min=c["min"], max=c["max"]) for role, c in workers.items()
    }
    check_room([b.min for b in bounds.values()], limits.max_workers)
    return limits, bounds


def is_draining(
    limits: Limits, draining: bool, cpu: float, memory: float
) -> bool:
    if cpu > limits.soft_cpu_percent or memory > limits.soft_memory_percent:
        return True
    calm = (
        cpu < limits.resume_below_cpu_percent
        and memory < limits.resume_below_memory_percent
    )
    return draining and not calm


def over_hard(limits: Limits, cpu: float, memory: float) -> bool:
    return cpu > limits.hard_cpu_percent or memory > limits.hard_memory_percent


def plan(
    limits: Limits,
    bounds: dict[str, Bounds],
    running: dict[str, int],
    jobs: dict[str, int],
    draining: bool,
    busy: bool = True,
) -> tuple[str | None, list[str]]:
    """At most one role to start, and the roles with a worker to spare."""
    room = sum(running.values()) < limits.max_workers
    if draining:
        # Offer every worker above the minimum; only idle ones get retired.
        spare = [r for r in bounds if running[r] > bounds[r].min]
        # With nothing running, still staff a role with jobs and no worker.
        stuck = [r for r in bounds if not busy and jobs[r] and not running[r]]
        return (stuck[0] if stuck and room else None), spare
    wanted = {r: max(b.min, min(b.max, jobs[r])) for r, b in bounds.items()}
    if sum(running.values()) > limits.max_workers:  # it was lowered
        return None, [r for r in bounds if running[r] > bounds[r].min]
    spare = [r for r in bounds if running[r] > wanted[r]]
    short = [r for r in bounds if running[r] < wanted[r]]

    def urgency(role: str) -> tuple:
        # Roles below their minimum, then the most jobs per worker.
        backlog = jobs[role] / (running[role] + 1)
        return running[role] >= bounds[role].min, -backlog

    first = min(short, key=urgency, default=None)
    return (first if room else None), spare


class Meter:
    """CPU and memory of this process and its descendants, in % of the host."""

    def __init__(self):
        self.seen: dict[int, psutil.Process] = {}

    def sample(self) -> tuple[float, float]:
        me = psutil.Process()
        cpu, memory, current = 0.0, 0, {}
        for found in [me, *me.children(recursive=True)]:
            # CPU use is measured since the previous call on the same object.
            process = self.seen.get(found.pid, found)
            try:
                cpu += process.cpu_percent()
                memory += process.memory_info().rss
            except psutil.Error:
                continue  # gone, or not ours to read
            current[process.pid] = process
        self.seen = current
        total = psutil.virtual_memory().total
        return cpu / psutil.cpu_count(), 100 * memory / total
