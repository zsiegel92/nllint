from collections.abc import Awaitable, Callable
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

JobKind = Literal["lint", "agent"]


class Job(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    user_id: int = Field(ge=0)
    kind: JobKind
    id: int = Field(gt=0)
    position: int = Field(default=0, ge=0)
    delay_seconds: float = Field(default=0, ge=0, allow_inf_nan=False)

    @classmethod
    def receive(cls, payload: str, expected: JobKind) -> "Job":
        job = cls.model_validate_json(payload)
        if job.kind != expected:
            raise ValueError(f"Expected {expected} job, received {job.kind}")
        return job


DispatchJobs = Callable[[list[Job]], Awaitable[None]]
