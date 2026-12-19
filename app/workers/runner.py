"""Run / resume the graph for one thread, mirror its state into the tasks/approvals tables and
publish events. Celery tasks are thin wrappers around start_run / resume_run (app/workers/tasks.py).

The last event of every run is approval_required, done or error (docs/ARCHITECTURE.md §5).
"""

from functools import lru_cache

import structlog
from langchain_core.messages import AIMessage
from langgraph.errors import GraphRecursionError
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command

from app.graph.builder import build_graph, new_message_input, run_config
from app.graph.nodes import ESCALATION, SUPERVISOR
from app.memory import tasks
from app.memory.checkpointer import get_checkpointer
from app.workers import events

log = structlog.get_logger()


@lru_cache
def graph() -> CompiledStateGraph:
    """One compiled graph per worker process, always on the Postgres checkpointer."""
    return build_graph(get_checkpointer())


def events_from_update(chunk: dict) -> list[dict]:
    """Map one `updates` stream chunk to publish() kwargs. node_update carries field names only."""
    out = []
    for node, update in chunk.items():
        if node == "__interrupt__":
            continue  # handled after the stream, from the checkpoint
        update = update or {}
        if node == SUPERVISOR and "next_agent" in update:
            out.append(
                {
                    "type_": "routing",
                    "node": node,
                    "data": {
                        "next_agent": update["next_agent"],
                        "reason": update.get("routing_reason"),
                    },
                }
            )
        out.append({"type_": "node_update", "node": node, "data": {"fields": sorted(update)}})
        for m in update.get("messages") or []:
            if isinstance(m, AIMessage):
                out.append(
                    {"type_": "assistant_message", "node": node, "data": {"content": m.content}}
                )
        if node == ESCALATION and update.get("pending_action"):
            out.append(
                {
                    "type_": "escalated",
                    "node": node,
                    "data": {
                        "severity": update["pending_action"]["priority"],
                        "red_flags": update.get("red_flags") or [],
                    },
                }
            )
    return out


def start_run(
    thread_id: str, patient_id: str | None, message: str, celery_task_id: str | None = None
) -> str:
    tasks.ensure_task(thread_id, patient_id)
    row = tasks.get_task(thread_id)
    if celery_task_id and row["celery_task_id"] == celery_task_id:
        # Celery redelivered this task (acks_late): a worker died mid-run, or it already finished.
        if row["status"] != "running":
            log.info("run_duplicate_noop", thread_id=thread_id)
            return "noop"
        snap = graph().get_state(run_config(thread_id))
        if snap.next:
            log.info("run_redelivered_resume", thread_id=thread_id)
            return _execute(thread_id, None, celery_task_id, True)  # continue from the checkpoint
        said = [m.content for m in snap.values.get("messages", []) if m.type == "human"]
        # shortcut: if the same text was also this patient's previous message and the crash came before
        # the graph saw it, this finishes without re-running it; key on a per-run id if that ever matters
        if said and said[-1] == message:
            log.info("run_redelivered_finish", thread_id=thread_id)
            return _finish(thread_id)  # the graph ended; only the status was not saved
    return _execute(
        thread_id, new_message_input(thread_id, patient_id, message), celery_task_id, False
    )


def resume_run(
    thread_id: str, approval_id: str, decision: dict, celery_task_id: str | None = None
) -> str:
    """Idempotent: resumes only if `approval_id` is the interrupt the thread is waiting on."""
    snap = graph().get_state(run_config(thread_id))
    pending = snap.interrupts[0].value if snap.interrupts else None
    if not pending or pending["approval_id"] != approval_id:
        log.info("resume_noop", thread_id=thread_id, approval_id=approval_id)
        return "noop"
    events.publish(
        thread_id,
        "approval_resolved",
        {"approval_id": approval_id, "decision": decision.get("decision")},
    )
    return _execute(thread_id, Command(resume=decision), celery_task_id, True)


def _execute(thread_id: str, graph_input, celery_task_id: str | None, resumed: bool) -> str:
    tasks.set_status(thread_id, "running", celery_task_id)
    events.publish(thread_id, "run_started", {"task_id": celery_task_id, "resumed": resumed})
    try:
        for chunk in graph().stream(graph_input, run_config(thread_id), stream_mode="updates"):
            for event in events_from_update(chunk):
                events.publish(thread_id, **event)
    except GraphRecursionError:
        # the checkpoint is kept; a clinician can look at it. Not retried: it would loop again.
        _fail(thread_id, "recursion_limit", "graph step limit reached")
        return "failed"
    except Exception as e:
        _fail(thread_id, "internal", type(e).__name__)
        raise  # let Celery record the failure
    return _finish(thread_id)


def _fail(thread_id: str, code: str, message: str) -> None:
    log.error("run_failed", thread_id=thread_id, code=code, message=message)
    tasks.set_status(thread_id, "failed")
    events.publish(thread_id, "error", {"code": code, "message": message})


def _finish(thread_id: str) -> str:
    snap = graph().get_state(run_config(thread_id))
    if snap.interrupts:
        pending = snap.interrupts[0].value
        tasks.record_pending_approval(thread_id, pending)
        tasks.set_status(thread_id, "awaiting_approval")
        events.publish(thread_id, "approval_required", pending)
        return "awaiting_approval"
    status = snap.values.get("status", "completed")
    tasks.set_status(thread_id, status)
    events.publish(thread_id, "done", {"status": status})
    return status
