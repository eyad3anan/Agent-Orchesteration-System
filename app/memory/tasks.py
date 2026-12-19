"""tasks / approvals rows: the queryable mirror of each thread's state (the checkpoint is the
source of truth for the graph; these rows serve the API, the approval queue and audits)."""

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert

from app.memory.audit import write_audit
from app.memory.models import Approval, Task, get_engine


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
            )
            .on_conflict_do_nothing(index_elements=["approval_id"])
            .returning(Approval.approval_id)  # rowcount is -1 for ON CONFLICT with psycopg
        ).first()
        if inserted:
            write_audit(conn, thread_id, "system", "proposal_created", pending)
