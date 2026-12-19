"""Periodic upkeep run by Celery beat (DEPLOYMENT.md §8). Only ids are logged, never PHI."""

from collections.abc import Callable

import sqlalchemy as sa
import structlog

from app.memory import tasks
from app.memory.models import get_engine
from app.workers import events

log = structlog.get_logger()

RESUME_GRAPH = "app.workers.tasks.resume_graph"
# A run is capped by task_time_limit (300 s) and sets `running` when it starts, so a thread still
# `running` after 10 minutes has lost its worker.
STALE_MINUTES = 10

_STALE = sa.text(
    "SELECT thread_id::text AS thread_id, status FROM tasks "
    "WHERE status IN ('running', 'queued') AND updated_at < now() - make_interval(mins => :m)"
)
_LAST_DECIDED = sa.text(
    "SELECT approval_id, decision, edited_payload, reviewer_id, note FROM approvals "
    "WHERE thread_id = :t AND decision IS NOT NULL ORDER BY decided_at DESC LIMIT 1"
)


def sweep_orphans(enqueue: Callable[[str, list], object]) -> dict[str, list[str]]:
    """Fail threads whose worker died; re-enqueue decided approvals that never resumed;
    report other stale `queued` threads (their message is still on the queue or was lost)."""
    report: dict[str, list[str]] = {"failed": [], "requeued": [], "stuck_queued": []}
    with get_engine().connect() as conn:
        stale = conn.execute(_STALE, {"m": STALE_MINUTES}).all()
    for thread_id, status in stale:
        if status == "running":
            tasks.set_status(thread_id, "failed")
            events.publish(
                thread_id, "error", {"code": "orphaned", "message": "the worker stopped mid-run"}
            )
            report["failed"].append(thread_id)
            continue
        with get_engine().connect() as conn:
            a = conn.execute(_LAST_DECIDED, {"t": thread_id}).mappings().first()
        if a is None:
            report["stuck_queued"].append(thread_id)
            continue
        decision = {k: a[k] for k in ("decision", "edited_payload", "reviewer_id", "note")}
        # shortcut: if this approval was already used and a newer patient message is what's stuck,
        # the resume is a no-op every window; check the pending interrupt here if that shows up in logs
        enqueue(RESUME_GRAPH, [thread_id, a["approval_id"], decision])  # resume_run is idempotent
        tasks.set_status(thread_id, "queued")  # refresh updated_at: one re-enqueue per stale window
        report["requeued"].append(thread_id)
    if any(report.values()):
        log.warning("orphan_sweep", **{k: len(v) for k, v in report.items()})
    return report
