from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field, model_validator


class JobStatus(StrEnum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


class TokenUsage(BaseModel):
    complete: bool = True
    model: str | None = None
    prompt_tokens: int = Field(default=0, ge=0)
    completion_tokens: int = Field(default=0, ge=0)
    total_tokens: int = Field(ge=0)


class JobItemInput(BaseModel):
    seq_no: int = Field(ge=0)
    payload: dict[str, Any]


class CreateBatchJobRequest(BaseModel):
    job_type: str = Field(min_length=1)
    max_concurrency: int = Field(default=5, ge=1)
    items: list[JobItemInput] = Field(min_length=1)

    @model_validator(mode="after")
    def unique_sequence(self):
        if len({item.seq_no for item in self.items}) != len(self.items):
            raise ValueError("子任务序号重复")
        return self


class JobItemResult(BaseModel):
    result_json: Any
    usage: TokenUsage


class JobItemSnapshot(BaseModel):
    seq_no: int
    status: JobStatus
    retry_count: int
    title: str | None = None
    error_message: str | None = None
    result_json: Any = None


class JobSnapshot(BaseModel):
    items: list[JobItemSnapshot] = Field(default_factory=list)
    job_id: str
    job_type: str
    max_concurrency: int
    status: JobStatus
    cancel_requested: bool
    total_items: int
    completed_items: int
    failed_items: int
    cancelled_items: int
    total_tokens: int


class SSEEvent(BaseModel):
    event_type: str
    data: dict[str, Any]
