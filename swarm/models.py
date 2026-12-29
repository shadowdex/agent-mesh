from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Stage = Literal["develop", "review"]


class Job(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_id: str = Field(pattern=r"^[a-z0-9-]{1,64}$")
    stage: Stage
    revision: int = Field(ge=0)


class Result(BaseModel):
    commit: str
    passed: bool = True
    detail: str = ""
    tokens: int = 0
    cost_usd: float | None = None  # None means unknown, not free
