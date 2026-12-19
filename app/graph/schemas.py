"""Structured outputs the LLMs must return.
Groq strict mode: no free-form dicts and no numeric/length constraints (min/max/maxLength);
nodes clamp values in code instead (see AGENT_SPECS)."""

from typing import Literal

from pydantic import BaseModel

AgentChoice = Literal["intake", "triage", "knowledge", "scheduling", "escalation", "FINISH"]


class RouteDecision(BaseModel):
    next_agent: AgentChoice
    reason: str


class Vital(BaseModel):
    name: Literal["hr", "sbp", "dbp", "rr", "spo2", "temp_c"]
    value: float


class SymptomRecordOut(BaseModel):
    chief_complaint: str | None
    onset: str | None
    duration_hours: float | None
    severity_0_10: int | None
    age_years: float | None
    symptoms: list[str]
    vitals: list[Vital]
    history: list[str]
    complete: bool


class IntakeResult(BaseModel):
    symptom_record: SymptomRecordOut
    follow_up_question: str | None


class TriageProposalOut(BaseModel):
    esi_level: int
    rationale: str
    red_flags: list[str]
    citations: list[str]
    confidence: float


class KnowledgeAnswer(BaseModel):
    answer: str
    citations: list[str]
    insufficient_evidence: bool


class SlotChoice(BaseModel):
    slot_id: str | None
    reason: str
