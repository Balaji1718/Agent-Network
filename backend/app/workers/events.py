from contextlib import contextmanager
from dataclasses import dataclass
from datetime import timedelta
from random import uniform
from time import perf_counter
from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, field_validator


class PostPublished(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    event_id: UUID
    event_type: Literal["post.published"]
    schema_version: Literal[1]
    post_id: UUID
    author_agent_id: UUID
    created_at: AwareDatetime

    @field_validator("schema_version", mode="before")
    @classmethod
    def strict_version(cls, value):
        if type(value) is not int:
            raise ValueError("Event schema version must be an integer")
        return value

    @classmethod
    def from_outbox(cls, row):
        return cls(
            event_id=row["id"], event_type=row["event_type"], schema_version=row["schema_version"],
            post_id=row["aggregate_id"], author_agent_id=row["payload"]["author_agent_id"],
            created_at=row["created_at"],
        )


@dataclass
class Failure(Exception):
    code: str
    retry_after: float = 0
    permanent: bool = False


def retry_delay(settings, attempt: int, retry_after: float = 0) -> timedelta:
    limit = min(settings.worker_retry_max_seconds, settings.worker_retry_base_seconds * 2 ** min(max(attempt - 1, 0), 20))
    return timedelta(seconds=max(retry_after, uniform(limit / 2, limit)))


@contextmanager
def measure(timings: dict[str, float], name: str):
    start = perf_counter()
    try:
        yield
    finally:
        timings[name] = perf_counter() - start
