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


def new_pending(**kw):
    return PENDING | {"approval_id": f"ap_{uuid.uuid4().hex[:8]}"} | kw


def test_pending_card_is_stored_for_the_queue():
    t = str(uuid.uuid4())
    tasks.ensure_task(t, patient_id=None)
    pending = new_pending(context={"retrieved": []})
    tasks.record_pending_approval(t, pending)
    assert tasks.get_approval(t, pending["approval_id"])["card"] == pending
    assert tasks.get_approval(str(uuid.uuid4()), pending["approval_id"]) is None  # wrong thread


def test_claim_for_message_new_existing_busy_and_unknown():
    outcome, t = tasks.claim_for_message(None, None)
    assert outcome == "ok" and tasks.get_task(t)["status"] == "queued"
    assert tasks.claim_for_message(t, None) == ("conflict", t)  # already queued
    tasks.set_status(t, "awaiting_patient")
    assert tasks.claim_for_message(t, None) == ("ok", t)
    tasks.set_status(t, "awaiting_approval")
    assert tasks.claim_for_message(t, None)[0] == "conflict"
    assert tasks.claim_for_message(str(uuid.uuid4()), None)[0] == "not_found"
    assert tasks.claim_for_message(None, "pt_does_not_exist")[0] == "unknown_patient"


def test_claim_hides_threads_of_other_patients():
    t = str(uuid.uuid4())
    tasks.ensure_task(t, patient_id=None, status="completed")
    assert tasks.claim_for_message(t, "pt_demo")[0] == "not_found"


def test_decide_approval_claims_once_and_audits():
    t = str(uuid.uuid4())
    tasks.ensure_task(t, patient_id=None, status="awaiting_approval")
    pending = new_pending()
    tasks.record_pending_approval(t, pending)
    d = {"decision": "approved", "reviewer_id": "nurse_1", "edited_payload": None, "note": None}
    assert tasks.decide_approval(t, pending["approval_id"], d) == "claimed"
    assert tasks.get_task(t)["status"] == "queued"  # so the stream keeps following the resume
    assert tasks.decide_approval(t, pending["approval_id"], d) == "duplicate"
    assert (
        tasks.decide_approval(t, pending["approval_id"], d | {"decision": "rejected"}) == "conflict"
    )
    assert tasks.decide_approval(t, "ap_missing", d) == "not_found"
    with get_engine().connect() as conn:
        n = conn.execute(
            sa.text(
                "SELECT count(*) FROM audit_log WHERE thread_id=:t AND event='approval_decided'"
            ),
            {"t": t},
        ).scalar()
    assert n == 1


def test_pending_queue_orders_by_priority_then_age_and_filters():
    t = str(uuid.uuid4())
    tasks.ensure_task(t, patient_id=None)
    normal = new_pending(priority="normal")
    critical = new_pending(action="emergency_escalation", priority="critical")
    high = new_pending(priority="high")
    for p in (normal, critical, high):
        tasks.record_pending_approval(t, p)
    mine = [
        c["approval_id"]
        for c in tasks.list_pending(limit=500)
        if c["approval_id"] in {normal["approval_id"], critical["approval_id"], high["approval_id"]}
    ]
    assert mine == [critical["approval_id"], high["approval_id"], normal["approval_id"]]
    only = tasks.list_pending(action="emergency_escalation", limit=500)
    assert {c["action"] for c in only} == {"emergency_escalation"}
    assert "created_at" in only[0]
    assert {c["thread_id"] for c in tasks.list_pending(thread_id=t, limit=10)} == {t}
