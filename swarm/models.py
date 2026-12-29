"""What travels between agents: jobs, results and where a task goes next."""

from dataclasses import dataclass, field
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

# A built-in queue or the name of a role you defined.
Stage = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{1,30}$")]


class Job(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_id: str = Field(pattern=r"^[a-z0-9-]{1,64}$")
    stage: Stage
    revision: int = Field(ge=0)


class Result(BaseModel):
    commit: str = ""
    passed: bool = True
    detail: str = ""
    tokens: int = 0
    cost_usd: float | None = None  # None means unknown, not free


@dataclass
class Outcome:
    """How a step ended. All of it is saved at once, or not at all."""

    result: Result
    status: str
    follow_up: Job | None = None
    fields: dict[str, str] = field(default_factory=dict)
