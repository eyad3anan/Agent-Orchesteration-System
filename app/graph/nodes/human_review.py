"""The ONLY place the graph pauses for a human (CLAUDE.md rule 2, GUARDRAILS §1).

Proposal nodes store `pending_action` and come here. interrupt() pauses and checkpoints; the run
resumes with Command(resume=decision). On resume LangGraph re-runs this node from the top, so
nothing before interrupt() may have side effects, and side effects after it are idempotent.
"""

from datetime import UTC, datetime
from typing import Literal

from langchain_core.messages import AIMessage
from langgraph.types import Command, interrupt

from app.graph.nodes import FINALIZE, SUPERVISOR
from app.graph.state import AgentState, Approval
from app.tools import scheduling as sched

DECLINED_BOOKING = "A staff member will contact you to arrange your appointment."
REJECTED_MESSAGE = "A clinician will follow up with you about your question."


def validate_decision(raw: dict, pending: dict) -> dict:
    """Second line of defence (the API validates first). Raises ValueError on a bad decision."""
    decision = raw.get("decision")
    if decision not in pending["allowed_decisions"]:
        raise ValueError(f"decision {decision!r} not allowed for {pending['action']}")
    if not raw.get("reviewer_id"):
        raise ValueError("reviewer_id is required")
    edited = raw.get("edited_payload") or None
    if decision == "edited":
        if not edited or set(edited) - set(pending["editable_fields"]):
            raise ValueError(f"edited_payload may only change {pending['editable_fields']}")
        _check_edit_values(edited, pending)
    if decision == "rejected" and not raw.get("note"):
        raise ValueError("a note is required when rejecting")
    return {**raw, "edited_payload": edited if decision == "edited" else None}


def booking_message(slot: dict) -> str:
    when = (
        datetime.fromisoformat(slot["start"]).astimezone(UTC).strftime("%a %d %b %Y, %H:%M UTC")
        if slot.get("start")
        else "your appointment"
    )
    return f"You're booked for {when} with {slot.get('clinician') or 'a clinician'}."


def _check_edit_values(edited: dict, pending: dict) -> None:
    esi = edited.get("esi_level")
    if "esi_level" in edited and (type(esi) is not int or not 1 <= esi <= 5):
        raise ValueError("esi_level must be an integer 1-5")
    for text_field in ("rationale", "rendered_text"):
        if text_field in edited and not (
            isinstance(edited[text_field], str) and edited[text_field].strip()
        ):
            raise ValueError(f"{text_field} must be non-empty text")
    offered = {s["slot_id"] for s in pending.get("context", {}).get("available", [])}
    if "slot_id" in edited and edited["slot_id"] not in offered:
        raise ValueError("slot_id must be one of the offered slots")


def human_review(state: AgentState) -> Command[Literal["supervisor", "finalize"]]:
    pending = state["pending_action"]
    d = validate_decision(interrupt(pending), pending)

    tid, pid = state.get("thread_id", ""), state.get("patient_id") or "anonymous"
    approval = Approval(
        approval_id=pending["approval_id"],
        action=pending["action"],
        decision=d["decision"],
        edited_payload=d["edited_payload"],
        reviewer_id=d["reviewer_id"],
        note=d.get("note"),
        decided_at=datetime.now(UTC).isoformat(),
    )
    update: dict = {"approvals": [approval], "pending_action": None, "status": "running"}
    action, decision, edited = pending["action"], d["decision"], d["edited_payload"] or {}

    if action == "assign_esi":
        if decision == "rejected":
            update["triage"] = None  # supervisor sends it back to triage with the note
        elif decision == "edited":
            triage = dict(state["triage"])
            if "esi_level" in edited:
                triage["esi_level"] = max(1, min(5, int(edited["esi_level"])))
            if "rationale" in edited:
                triage["rationale"] = str(edited["rationale"])
            update["triage"] = triage

    elif action == "book_appointment":
        if decision == "rejected":
            update |= {"booking": {"status": "declined"}, "messages": [AIMessage(DECLINED_BOOKING)]}
        else:
            slot_id = edited.get("slot_id") or pending["proposal"]["slot_id"]
            slot = next(
                (s for s in pending["context"]["available"] if s["slot_id"] == slot_id),
                {"slot_id": slot_id, "start": None, "clinician": None},
            )
            try:
                sched.book_appointment(
                    slot_id, pid, tid, idempotency_key=f"{tid}:{pending['approval_id']}"
                )
            except sched.SlotUnavailable:
                update |= {
                    "booking": {"status": "declined", "reason": "slot taken"},
                    "messages": [AIMessage(DECLINED_BOOKING)],
                }
            else:
                update |= {
                    "booking": {"status": "booked", **slot},
                    "messages": [AIMessage(booking_message(slot))],
                }

    elif action == "send_message":
        if decision == "rejected":
            update["messages"] = [AIMessage(REJECTED_MESSAGE)]
        else:
            text = edited.get("rendered_text") or pending["proposal"]["rendered_text"]
            sched.send_patient_message(
                pid,
                pending["proposal"]["template_id"],
                text,
                tid,
                f"{tid}:{pending['approval_id']}",
            )
            update["messages"] = [AIMessage(text)]

    elif action == "emergency_escalation":  # acknowledged by a clinician
        return Command(goto=FINALIZE, update=update | {"status": "escalated"})

    return Command(goto=SUPERVISOR, update=update)
