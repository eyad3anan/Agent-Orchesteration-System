"""App tables (Alembic-managed). LangGraph checkpoint tables are NOT here: see checkpointer.py."""

import uuid
from datetime import date, datetime
from functools import lru_cache

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Text,
    create_engine,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.config import get_settings

TASK_STATUSES = (
    "queued",
    "running",
    "awaiting_patient",
    "awaiting_approval",
    "escalated",
    "completed",
    "failed",
)


class Base(DeclarativeBase):
    pass


def _now() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class Patient(Base):
    __tablename__ = "patients"
    patient_id: Mapped[str] = mapped_column(Text, primary_key=True)
    display_name: Mapped[str] = mapped_column(Text)  # PHI: never sent to LLMs
    dob: Mapped[date | None] = mapped_column(Date)
    created_at: Mapped[datetime] = _now()


class Task(Base):
    __tablename__ = "tasks"
    thread_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    patient_id: Mapped[str | None] = mapped_column(ForeignKey("patients.patient_id"))
    status: Mapped[str] = mapped_column(Text)
    celery_task_id: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _now()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
    __table_args__ = (
        CheckConstraint(f"status IN {TASK_STATUSES}", name="tasks_status_check"),
        Index("ix_tasks_status_updated", "status", "updated_at"),
    )


class Approval(Base):
    __tablename__ = "approvals"
    approval_id: Mapped[str] = mapped_column(Text, primary_key=True)
    thread_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tasks.thread_id"))
    action: Mapped[str] = mapped_column(Text)  # assign_esi | book_appointment | send_message | ...
    priority: Mapped[str] = mapped_column(Text)  # critical | high | normal
    proposal: Mapped[dict] = mapped_column(JSONB)
    card: Mapped[dict | None] = mapped_column(
        JSONB
    )  # full approval_required payload, for the queue
    decision: Mapped[str | None] = mapped_column(Text)  # null = pending
    edited_payload: Mapped[dict | None] = mapped_column(JSONB)
    reviewer_id: Mapped[str | None] = mapped_column(Text)
    note: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _now()
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (Index("ix_approvals_queue", "decision", "priority", "created_at"),)


class AuditLog(Base):
    """Append-only: a DB trigger (see migration) rejects UPDATE and DELETE."""

    __tablename__ = "audit_log"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    thread_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    actor: Mapped[str] = mapped_column(Text)  # 'agent:triage' | 'user:nurse_42' | 'system'
    event: Mapped[str] = mapped_column(Text)
    payload_hash: Mapped[str] = mapped_column(Text)
    payload: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = _now()


class Slot(Base):
    __tablename__ = "slots"
    slot_id: Mapped[str] = mapped_column(Text, primary_key=True)
    start_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    clinician: Mapped[str] = mapped_column(Text)
    booked: Mapped[bool] = mapped_column(default=False, server_default="false")


class Booking(Base):
    __tablename__ = "bookings"
    idempotency_key: Mapped[str] = mapped_column(Text, primary_key=True)
    slot_id: Mapped[str] = mapped_column(ForeignKey("slots.slot_id"))
    patient_id: Mapped[str] = mapped_column(Text)
    thread_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    created_at: Mapped[datetime] = _now()


class Outbox(Base):
    __tablename__ = "outbox"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    patient_id: Mapped[str] = mapped_column(Text)
    template_id: Mapped[str] = mapped_column(Text)
    rendered_text: Mapped[str] = mapped_column(Text)
    idempotency_key: Mapped[str] = mapped_column(Text, unique=True)
    created_at: Mapped[datetime] = _now()


def sqlalchemy_url(url: str) -> str:
    # DATABASE_URL is the plain libpq form (psycopg/checkpointer); SQLAlchemy needs the driver name
    return url.replace("postgresql://", "postgresql+psycopg://", 1)


@lru_cache
def get_engine() -> Engine:
    return create_engine(sqlalchemy_url(get_settings().DATABASE_URL), pool_pre_ping=True)
