"""Finalize: close the run and save a short redacted visit summary for future recall."""

from app.graph.nodes.common import approved_esi
from app.graph.state import AgentState
from app.tools import clinical


def visit_summary(state: AgentState) -> str:
    record = state.get("symptom_record") or {}
    booking = state.get("booking") or {}
    outcome = (
        "escalated to a clinician"
        if state.get("status") == "escalated"
        else f"booking {booking.get('status')} {booking.get('start') or ''}".strip()
        if booking
        else "no booking"
    )
    flags = [f for f in state.get("red_flags") or [] if not f.startswith("llm:")]
    return (
        f"Chief complaint: {record.get('chief_complaint') or 'unknown'}. "
        f"Approved ESI: {approved_esi(state) or 'none'}. "
        f"Red flags: {', '.join(flags) or 'none'}. Outcome: {outcome}."
    )


def finalize(state: AgentState) -> dict:
    status = "escalated" if state.get("status") == "escalated" else "completed"
    clinical.save_patient_summary(
        state.get("patient_id"),
        state.get("thread_id", ""),
        visit_summary(state),
        approved_esi(state),
    )
    return {"status": status}
