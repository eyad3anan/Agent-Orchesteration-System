"""tasks / approvals rows: the queryable mirror of each thread's state (the checkpoint is the
source of truth for the graph; these rows serve the API, the approval queue and audits)."""

import uuid

from sqlalchemy import case, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError

from app.memory.audit import write_audit
from app.memory.models import Approval, Task, get_engine

BUSY = ("queued", "running", "awaiting_approval")  # a new patient message must wait


def ensure_task(thread_id: str, patient_id: str | None, status: str = "queued") -> None:
    with get_engine().begin() as conn:
        conn.execute(
            insert(Task)
            .values(thread_id=thread_id, patient_id=patient_id, status=status)
            .on_conflict_do_nothing(index_elements=["thread_id"])
        )


def set_status(thread_id: str, status: str, celery_task_id: str | None = None) -> None:
    values = {"status": status} | ({"celery_task_id": celery_task_id} if celery_task_id else {})
    with get_engine().begin() as conn:
        conn.execute(update(Task).where(Task.thread_id == thread_id).values(**values))


def get_task(thread_id: str) -> dict | None:
    with get_engine().connect() as conn:
        row = conn.execute(select(Task).where(Task.thread_id == thread_id)).first()
    return dict(row._mapping) if row else None


def claim_for_message(thread_id: str | None, patient_id: str | None) -> tuple[str, str]:
    """Atomically mark a thread `queued` for a new patient message.
    Returns (ok | conflict | not_found | unknown_patient, thread_id). Another patient's thread
    reads as not_found, so its existence isn't revealed."""
    if thread_id is None:
        thread_id = str(uuid.uuid4())
        try:
            ensure_task(thread_id, patient_id)
        except IntegrityError:  # patient_id FK
            return "unknown_patient", thread_id
        return "ok", thread_id
    mine = (Task.thread_id == thread_id) & Task.patient_id.is_not_distinct_from(patient_id)
    with get_engine().begin() as conn:
        claimed = conn.execute(
            update(Task)
            .where(mine & Task.status.not_in(BUSY))
            .values(status="queued")
            .returning(Task.thread_id)
        ).first()
        if claimed:
            return "ok", thread_id
        exists = conn.execute(select(Task.thread_id).where(mine)).first()
    return ("conflict" if exists else "not_found"), thread_id


def record_pending_approval(thread_id: str, pending: dict) -> None:
    """Idempotent: a retried worker must not create a second queue entry or audit row."""
    with get_engine().begin() as conn:
        inserted = conn.execute(
            insert(Approval)
            .values(
                approval_id=pending["approval_id"],
                thread_id=thread_id,
                action=pending["action"],
                priority=pending["priority"],
                proposal=pending["proposal"],
                card=pending,
            )
            .on_conflict_do_nothing(index_elements=["approval_id"])
            .returning(Approval.approval_id)  # rowcount is -1 for ON CONFLICT with psycopg
        ).first()
        if inserted:
            write_audit(conn, thread_id, "system", "proposal_created", pending)


def get_approval(thread_id: str, approval_id: str) -> dict | None:
    with get_engine().connect() as conn:
        row = conn.execute(
            select(Approval).where(
                Approval.approval_id == approval_id, Approval.thread_id == thread_id
            )
        ).first()
    return dict(row._mapping) if row else None


def decide_approval(thread_id: str, approval_id: str, d: dict) -> str:
    """Claim the decision atomically: claimed | duplicate (same decision) | conflict | not_found.
    On claim the task goes back to `queued`, and the decision is audited (CLAUDE.md rule 12)."""
    this = (Approval.approval_id == approval_id) & (Approval.thread_id == thread_id)
    with get_engine().begin() as conn:
        claimed = conn.execute(
            update(Approval)
            .where(this & Approval.decision.is_(None))
            .values(
                decision=d["decision"],
                edited_payload=d.get("edited_payload"),
                reviewer_id=d["reviewer_id"],
                note=d.get("note"),
                decided_at=func.now(),
            )
            .returning(Approval.approval_id)
        ).first()
        if claimed:
            conn.execute(update(Task).where(Task.thread_id == thread_id).values(status="queued"))
            write_audit(
                conn,
                thread_id,
                d["reviewer_id"],
                "approval_decided",
                {"approval_id": approval_id} | d,
            )
            return "claimed"
        existing = conn.execute(select(Approval.decision).where(this)).scalar()
    if existing is None:
        return "not_found"
    return "duplicate" if existing == d["decision"] else "conflict"


def list_pending(
    action: str | None = None, limit: int = 50, thread_id: str | None = None
) -> list[dict]:
    """Undecided approval cards: critical, then high (ESI 1-2), then normal; oldest first."""
    rank = case({"critical": 0, "high": 1}, value=Approval.priority, else_=2)
    q = select(Approval.card, Approval.created_at, Approval.thread_id).where(
        Approval.decision.is_(None), Approval.card.is_not(None)
    )
    if action:
        q = q.where(Approval.action == action)
    if thread_id:
        q = q.where(Approval.thread_id == thread_id)
    with get_engine().connect() as conn:
        rows = conn.execute(q.order_by(rank, Approval.created_at).limit(limit)).all()
    return [card | {"created_at": at.isoformat(), "thread_id": str(tid)} for card, at, tid in rows]
