"""Triage: deterministic red flags first, then an ESI PROPOSAL with guideline citations.
It never finalises anything: the proposal goes to human_review (HITL H1)."""

from typing import Literal

from langgraph.types import Command

from app.graph.nodes import HUMAN_REVIEW, SUPERVISOR
from app.graph.nodes.common import (
    escalate_on_failure,
    latest_approval,
    new_approval_id,
    patient_text,
    to_json,
    usage,
)
from app.graph.schemas import TriageProposalOut
from app.graph.state import AgentState, PendingAction, TriageProposal
from app.llm import clients
from app.llm.prompts import load_prompt, render
from app.tools import clinical
from app.tools.red_flags import check_red_flags, is_critical


def format_chunks(chunks: list[dict]) -> str:
    return (
        "\n\n".join(
            f"[{c['chunk_id']}] ({c['source']} / {c['section']})\n{c['text']}" for c in chunks
        )
        or "none"
    )


def triage(state: AgentState) -> Command[Literal["supervisor", "human_review", "escalation"]]:
    record = state.get("symptom_record") or {}
    rule_flags = check_red_flags(record, patient_text(state))
    flags = list(dict.fromkeys([*(state.get("red_flags") or []), *rule_flags]))
    if any(is_critical(f) for f in flags):
        return Command(goto=SUPERVISOR, update={"red_flags": flags})  # supervisor escalates

    query = " ".join([record.get("chief_complaint") or "", *(record.get("symptoms") or [])]).strip()
    chunks = clinical.lookup_guideline(query or patient_text(state, last_only=True))
    rejected = latest_approval(state, "assign_esi")
    note = rejected["note"] if rejected and rejected["decision"] == "rejected" else None

    try:
        result = clients.chat(
            "triage",
            render(
                load_prompt("triage"),
                symptom_record=to_json(record),
                red_flags=to_json(flags),
                guideline_context=format_chunks(chunks),
                reviewer_note=note or "none",
            ),
            [{"role": "user", "content": "Produce the triage proposal as JSON."}],
            schema=TriageProposalOut,
            known_names=clinical.patient_names(state.get("patient_id")),
        )
    except clients.LLMUnavailable as e:
        return escalate_on_failure("triage", e)

    out = result.parsed
    chunk_ids = {c["chunk_id"] for c in chunks}
    # the LLM can add flags (prefixed, never critical) but cannot remove rule flags
    flags = list(
        dict.fromkeys([*flags, *(f"llm:{f}" for f in out.red_flags if not is_critical(f))])
    )
    proposal = TriageProposal(
        esi_level=max(1, min(5, out.esi_level)),
        rationale=out.rationale,
        red_flags=flags,
        citations=[c for c in out.citations if c in chunk_ids],
        confidence=max(0.0, min(1.0, out.confidence)),
    )
    pending = PendingAction(
        approval_id=new_approval_id(),
        action="assign_esi",
        priority="high" if proposal["esi_level"] <= 2 else "normal",
        proposal=dict(proposal),
        context={
            "patient_id": state.get("patient_id"),
            "symptom_record": record,
            "retrieved": [
                {"chunk_id": c["chunk_id"], "source": c["source"], "snippet": c["text"][:300]}
                for c in chunks
            ],
            "reviewer_note": note,
        },
        allowed_decisions=["approved", "edited", "rejected"],
        editable_fields=["esi_level", "rationale"],
    )
    return Command(
        goto=HUMAN_REVIEW,
        update={
            "triage": proposal,
            "red_flags": flags,
            "retrieved_context": chunks,
            "pending_action": pending,
            "status": "awaiting_approval",
            "token_usage": usage(state, result),
        },
    )
