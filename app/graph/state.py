"""AgentState: single source of truth. Mirrors docs/ARCHITECTURE.md §4; change both together."""

import operator
from typing import Annotated, Literal, TypedDict

from langchain_core.messages import AnyMessage
from langgraph.graph.message import add_messages

AgentName = Literal["intake", "triage", "knowledge", "scheduling", "escalation", "FINISH"]
ActionName = Literal["assign_esi", "book_appointment", "send_message", "emergency_escalation"]
Status = Literal[
    "running", "awaiting_patient", "awaiting_approval", "escalated", "completed", "failed"
]


class SymptomRecord(TypedDict, total=False):
    chief_complaint: str
    onset: str  # ISO date or free text ("2 days ago")
    duration_hours: float | None
    severity_0_10: int | None
    age_years: float | None  # needed for age-based red flags (e.g. infant fever)
    symptoms: list[str]
    vitals: dict[str, float]  # keys: hr, sbp, dbp, rr, spo2, temp_c
    history: list[str]  # relevant conditions / meds / allergies
    complete: bool


class TriageProposal(TypedDict):
    esi_level: int  # 1 (most urgent) .. 5
    rationale: str
    red_flags: list[str]
    citations: list[str]  # chroma chunk ids
    confidence: float  # 0..1


class PendingAction(TypedDict):
    """What the clinician sees (the `approval_required` event payload, docs/API_AND_EVENTS.md)."""

    approval_id: str
    action: ActionName
    priority: Literal["critical", "high", "normal"]
    proposal: dict
    context: dict
    allowed_decisions: list[str]
    editable_fields: list[str]


class Approval(TypedDict):
    approval_id: str
    action: ActionName
    decision: Literal["approved", "edited", "rejected"]
    edited_payload: dict | None
    reviewer_id: str
    note: str | None
    decided_at: str  # ISO datetime


class AgentState(TypedDict, total=False):
    # conversation
    messages: Annotated[list[AnyMessage], add_messages]  # patient-facing turns only
    thread_id: str
    patient_id: str | None

    # routing
    next_agent: AgentName
    routing_reason: str
    step_count: int  # per run: the run input resets it to 0
    agent_visits: dict[str, int]  # per thread

    # domain data
    symptom_record: SymptomRecord
    red_flags: list[str]
    triage: TriageProposal | None
    retrieved_context: list[dict]  # {chunk_id, text, source, section, score}
    patient_history_summary: str | None
    proposed_slot: dict | None  # {slot_id, start, clinician, urgency, reason}
    # {status: booked|declined|no_slots, ...}; set once, then never rescheduled
    booking: dict | None

    # HITL
    pending_action: PendingAction | None
    approvals: Annotated[list[Approval], operator.add]

    # control
    status: Status
    errors: Annotated[list[str], operator.add]
    token_usage: dict[str, int]  # per provider
