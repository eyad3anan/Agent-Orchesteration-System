"""Request/response schemas: the contract in docs/API_AND_EVENTS.md. Unknown fields are rejected."""

import uuid
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, StringConstraints

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
Status = Literal[
    "queued", "running", "awaiting_patient", "awaiting_approval", "escalated", "completed", "failed"
]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TaskCreate(Strict):
    thread_id: uuid.UUID | None = None
    patient_id: Annotated[str, StringConstraints(max_length=64)] | None = None
    message: Annotated[Text, StringConstraints(max_length=4000)]
    metadata: dict[str, str] | None = None  # accepted per the contract; not stored yet


class TaskAccepted(BaseModel):
    thread_id: str
    task_id: str
    status: Literal["queued"]
    stream_url: str


class Message(BaseModel):
    role: Literal["user", "assistant"]
    content: str


class PendingRef(BaseModel):
    approval_id: str
    action: str


class TaskView(BaseModel):
    thread_id: str
    patient_id: str | None
    status: Status
    created_at: datetime
    updated_at: datetime
    pending_approval: PendingRef | None
    messages: list[Message]


class ApprovalIn(Strict):
    approval_id: Annotated[Text, StringConstraints(max_length=64)]
    decision: Literal["approved", "edited", "rejected"]
    edited_payload: dict | None = None
    reviewer_id: Annotated[Text, StringConstraints(max_length=64)]
    note: Annotated[str, StringConstraints(max_length=2000)] | None = None


class ApprovalAccepted(BaseModel):
    thread_id: str
    approval_id: str
    status: Status


class Health(BaseModel):
    status: Literal["ok", "degraded"]
    postgres: str
    redis: str
    chroma: str
    workers: int
    queue_depth: int | None  # tasks waiting on the `graph` queue; None if Redis is down


class ErrorDetail(BaseModel):
    code: Literal[
        "validation_error",
        "unauthorized",
        "forbidden",
        "not_found",
        "conflict",
        "unavailable",
        "internal",
        "http_error",
    ]
    message: str


class ErrorBody(BaseModel):
    error: ErrorDetail
