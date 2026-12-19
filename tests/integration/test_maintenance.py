"""Orphan sweeper against real Postgres/Redis (DEPLOYMENT.md §8)."""

import uuid

import sqlalchemy as sa

from app.memory import tasks
from app.memory.models import get_engine
from app.workers import events, maintenance


def make_thread(status: str, minutes_old: int) -> str:
    t = str(uuid.uuid4())
    tasks.ensure_task(t, None, status=status)
    with get_engine().begin() as conn:
        conn.execute(
            sa.text(
                "UPDATE tasks SET status=:s, updated_at = now() - make_interval(mins => :m) WHERE thread_id=:t"
            ),
            {"s": status, "m": minutes_old, "t": t},
        )
    return t


def decided_approval(t: str) -> tuple[str, dict]:
    aid = f"ap_{uuid.uuid4().hex[:12]}"
    tasks.record_pending_approval(
        t,
        {
            "approval_id": aid,
            "action": "assign_esi",
            "priority": "normal",
            "proposal": {"esi_level": 4},
        },
    )
    decision = {"decision": "approved", "edited_payload": None, "reviewer_id": "dr_x", "note": None}
    assert tasks.decide_approval(t, aid, decision) == "claimed"
    return aid, decision


def age(t: str, minutes: int) -> None:
    with get_engine().begin() as conn:
        conn.execute(
            sa.text(
                "UPDATE tasks SET updated_at = now() - make_interval(mins => :m) WHERE thread_id=:t"
            ),
            {"m": minutes, "t": t},
        )


def test_stale_running_thread_is_failed_with_an_error_event():
    stale, fresh = make_thread("running", 30), make_thread("running", 1)
    report = maintenance.sweep_orphans(enqueue=lambda *a: None)
    assert tasks.get_task(stale)["status"] == "failed"
    assert tasks.get_task(fresh)["status"] == "running"
    last = events.replay(stale)[-1]
    assert last["type"] == "error" and last["data"]["code"] == "orphaned"
    assert stale in report["failed"] and fresh not in report["failed"]


def test_decided_approval_that_never_resumed_is_requeued_once_per_sweep():
    t = make_thread("awaiting_approval", 0)
    aid, decision = decided_approval(t)  # task now `queued`, but say the enqueue failed
    age(t, 30)
    sent = []
    report = maintenance.sweep_orphans(enqueue=lambda name, args: sent.append((name, args)))
    mine = [s for s in sent if s[1][0] == t]  # the test DB may hold older stale threads too
    assert mine == [("app.workers.tasks.resume_graph", [t, aid, decision])]
    assert t in report["requeued"]
    # touched: the next sweep (5 min later) does not enqueue it again
    maintenance.sweep_orphans(enqueue=lambda name, args: sent.append((name, args)))
    assert len([s for s in sent if s[1][0] == t]) == 1


def test_stale_queued_message_without_a_decision_is_only_reported():
    t = make_thread("queued", 30)
    sent = []
    report = maintenance.sweep_orphans(enqueue=lambda name, args: sent.append(args))
    assert t not in [a[0] for a in sent] and t in report["stuck_queued"]
    assert tasks.get_task(t)["status"] == "queued"
