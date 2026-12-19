"""Escalation: tell the patient right away with a FIXED template (never LLM text), build a
clinician handoff summary, then wait for a clinician to acknowledge (HITL H4)."""

from typing import Literal

from langchain_core.messages import AIMessage
from langgraph.types import Command

from app.config import get_settings
from app.graph.nodes import HUMAN_REVIEW
from app.graph.nodes.common import approved_esi, new_approval_id, patient_text, to_json, usage
from app.graph.state import AgentState, PendingAction
from app.llm import clients
from app.llm.prompts import load_prompt, load_template, render
from app.tools import clinical
from app.tools.red_flags import check_red_flags, is_critical

CRISIS_FLAGS = {"self_harm", "harm_to_others"}


def pick_template(state: AgentState) -> str:
    flags = set(state.get("red_flags") or [])
    if flags & CRISIS_FLAGS:
        return "crisis_line"
    esi = approved_esi(state)
    if any(is_critical(f) for f in flags) or (esi is not None and esi <= 2):
        return "emergency_now"
    return "clinician_handoff"  # stuck / limits / LLM outage: not an emergency message


def _fallback_summary(state: AgentState) -> list[str]:
    record = state.get("symptom_record") or {}
    return [
        f"Chief complaint: {record.get('chief_complaint') or 'unknown'}",
        f"Red flags: {', '.join(state.get('red_flags') or []) or 'none'}",
        f"Vitals: {to_json(record.get('vitals') or {})}",
        f"Escalation reason: {state.get('routing_reason') or 'unknown'}",
    ]


def escalation(state: AgentState) -> Command[Literal["human_review"]]:
    # second line of defence: never pick the non-emergency template without re-checking the rules
    flags = list(
        dict.fromkeys(
            [
                *(state.get("red_flags") or []),
                *check_red_flags(state.get("symptom_record"), patient_text(state)),
            ]
        )
    )
    state = {**state, "red_flags": flags}
    template_id = pick_template(state)
    text = load_template(template_id)
    if template_id == "crisis_line":
        text = render(text, crisis_line=get_settings().CRISIS_LINE)

    update: dict = {}
    try:
        result = clients.chat(
            "escalation",
            render(
                load_prompt("escalation"),
                patient_words=patient_text(state)[-2000:] or "none",
                symptom_record=to_json(state.get("symptom_record") or {}),
                red_flags=to_json(state.get("red_flags") or []),
                triage=to_json(state.get("triage")),
            ),
            [{"role": "user", "content": "Write the handoff summary."}],
            known_names=clinical.patient_names(state.get("patient_id")),
            max_tokens=1024,
        )
        bullets = [
            b.strip("-•* ").replace("**", "").strip() for b in result.text.splitlines() if b.strip()
        ]
        update["token_usage"] = usage(state, result)
    except clients.LLMUnavailable:
        bullets = _fallback_summary(state)

    critical = template_id != "clinician_handoff"
    pending = PendingAction(
        approval_id=new_approval_id(),
        action="emergency_escalation",
        priority="critical" if critical else "high",
        proposal={
            "summary_bullets": bullets,
            "red_flags": state.get("red_flags") or [],
            "patient_message": text,
            "reason": state.get("routing_reason"),
        },
        context={"patient_id": state.get("patient_id"), "template_id": template_id},
        allowed_decisions=["approved"],  # acknowledge only
        editable_fields=[],
    )
    return Command(
        goto=HUMAN_REVIEW,
        update=update
        | {
            "messages": [AIMessage(text)],  # safety-first: shown now, not after acknowledgement
            "red_flags": flags,
            "pending_action": pending,
            "status": "awaiting_approval",
        },
    )
