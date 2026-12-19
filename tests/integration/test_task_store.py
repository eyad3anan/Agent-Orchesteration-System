"""tasks / approvals rows the worker keeps in sync with the graph. Needs docker + migrations."""

import uuid

import sqlalchemy as sa

from app.memory.models import get_engine


def test_tasks_accepts_awaiting_patient_status():
    tid = uuid.uuid4()
    with get_engine().begin() as conn:
        conn.execute(
            sa.text("INSERT INTO tasks (thread_id, status) VALUES (:t, 'awaiting_patient')"),
            {"t": tid},
        )
        conn.execute(sa.text("DELETE FROM tasks WHERE thread_id=:t"), {"t": tid})


from app.memory import tasks  # noqa: E402

PENDING = {
    "approval_id": "",
    "action": "assign_esi",
    "priority": "normal",
    "proposal": {"esi_level": 4},
    "context": {},
    "allowed_decisions": ["approved", "edited", "rejected"],
    "editable_fields": ["esi_level"],
}


def test_ensure_task_is_idempotent_and_status_updates():
    t = str(uuid.uuid4())
    tasks.ensure_task(t, patient_id=None)
    tasks.ensure_task(t, patient_id=None)  # second call: no error, no duplicate
    assert tasks.get_task(t)["status"] == "queued"
    tasks.set_status(t, "running", celery_task_id="c-1")
    row = tasks.get_task(t)
    assert row["status"] == "running" and row["celery_task_id"] == "c-1"


def test_unknown_task_is_none():
    assert tasks.get_task(str(uuid.uuid4())) is None


def test_pending_approval_recorded_once_with_audit():
    t = str(uuid.uuid4())
    tasks.ensure_task(t, patient_id=None)
    pending = PENDING | {"approval_id": f"ap_{uuid.uuid4().hex[:8]}"}
    tasks.record_pending_approval(t, pending)
    tasks.record_pending_approval(t, pending)  # worker retry: still one row, one audit entry
    with get_engine().connect() as conn:
        rows = conn.execute(
            sa.text("SELECT action, priority, decision FROM approvals WHERE thread_id=:t"), {"t": t}
        ).all()
        audits = conn.execute(
            sa.text(
                "SELECT count(*) FROM audit_log WHERE thread_id=:t AND event='proposal_created'"
            ),
            {"t": t},
        ).scalar()
    assert rows == [("assign_esi", "normal", None)] and audits == 1
