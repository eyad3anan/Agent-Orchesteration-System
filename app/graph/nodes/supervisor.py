"""Supervisor: code guards first (safety, loop caps), then a structured LLM routing decision,
then hard constraints on that decision (docs/AGENT_SPECS.md, Supervisor)."""

from app.config import get_settings
from app.graph.nodes import (
    ESCALATION,
    FINALIZE,
    INTAKE,
    KNOWLEDGE,
    SCHEDULING,
    TRIAGE,
    WORKERS,
)
from app.graph.nodes.common import approved_esi, latest_approval, patient_text, to_json, usage
from app.graph.schemas import RouteDecision
from app.graph.state import AgentState
from app.llm import clients
from app.llm.prompts import load_prompt, render
from app.tools import clinical
from app.tools.red_flags import check_red_flags, is_critical

FINISH = "FINISH"


def summarize_state(state: AgentState) -> str:
    record = state.get("symptom_record") or {}
    triage = state.get("triage")
    esi_approval = latest_approval(state, "assign_esi")
    return to_json(
        {
            "symptom_record_complete": bool(record.get("complete")),
            "chief_complaint": record.get("chief_complaint"),
            "red_flags": state.get("red_flags") or [],
            "triage_proposal": {"esi_level": triage["esi_level"]} if triage else None,
            "triage_review": esi_approval["decision"] if esi_approval else None,
            "approved_esi": approved_esi(state),
            "booking": (state.get("booking") or {}).get("status"),
            "last_patient_message": patient_text(state, last_only=True),
            "last_reply_to_patient_was_answer": bool(state.get("messages"))
            and state["messages"][-1].type == "ai",
            "agent_visits": state.get("agent_visits") or {},
        }
    )


def allowed(choice: str, state: AgentState) -> bool:
    record = state.get("symptom_record") or {}
    esi = approved_esi(state)
    if choice == INTAKE:
        return not record.get("complete")
    if choice == TRIAGE:
        return bool(record.get("complete")) and not state.get("triage")
    if choice == SCHEDULING:
        return esi is not None and esi >= 3 and not state.get("booking")
    if choice == KNOWLEDGE:  # only for a question the patient is still waiting on
        msgs = state.get("messages") or []
        return bool(msgs) and msgs[-1].type == "human"
    return True  # escalation, FINISH


def rule_route(state: AgentState) -> str:
    """Deterministic happy path; used when the LLM picks something not allowed."""
    if not (state.get("symptom_record") or {}).get("complete"):
        return INTAKE
    if not state.get("triage"):
        return TRIAGE
    esi = approved_esi(state)
    if esi is not None and esi <= 2:
        return ESCALATION
    if esi is not None and not state.get("booking"):
        return SCHEDULING
    return FINISH


def _guard(state: AgentState, steps: int, visits: dict[str, int]) -> tuple[str, str] | None:
    s = get_settings()
    if state.get("status") == "escalated":
        return FINISH, "thread already escalated to a clinician"
    if any(is_critical(f) for f in state.get("red_flags") or []):
        return ESCALATION, "critical red flag"
    if steps >= s.MAX_GRAPH_STEPS - 2:
        return ESCALATION, "step limit reached"
    if visits and max(visits.values()) >= s.MAX_AGENT_VISITS:
        return ESCALATION, "agent visit limit reached"
    if sum((state.get("token_usage") or {}).values()) >= s.MAX_TOKENS_PER_THREAD:
        return ESCALATION, "token budget exhausted"
    esi = approved_esi(state)
    if esi is not None and esi <= 2:
        return ESCALATION, f"approved ESI {esi}"
    esi_review = latest_approval(state, "assign_esi")
    if esi_review and esi_review["decision"] == "rejected" and not state.get("triage"):
        return TRIAGE, "clinician rejected the triage proposal"
    return None


def current_red_flags(state: AgentState) -> list[str]:
    """Stored flags + the deterministic rules on the patient's raw words, before any LLM runs."""
    fresh = check_red_flags(state.get("symptom_record"), patient_text(state))
    return list(dict.fromkeys([*(state.get("red_flags") or []), *fresh]))


def supervisor(state: AgentState) -> dict:
    steps = state.get("step_count", 0) + 1
    visits = dict(state.get("agent_visits") or {})
    flags = current_red_flags(state)
    update: dict = {"step_count": steps, "red_flags": flags}
    state = {**state, "red_flags": flags}

    if guarded := _guard(state, steps, visits):
        choice, reason = guarded
    else:
        try:
            result = clients.chat(
                "supervisor",
                render(load_prompt("supervisor"), state_summary=summarize_state(state)),
                [{"role": "user", "content": "Choose the next specialist."}],
                schema=RouteDecision,
                known_names=clinical.patient_names(state.get("patient_id")),
            )
        except clients.LLMUnavailable as e:
            choice, reason = ESCALATION, "routing LLM unavailable"
            update["errors"] = [f"supervisor: {e}"[:500]]
        else:
            update["token_usage"] = usage(state, result)
            choice, reason = result.parsed.next_agent, result.parsed.reason[:300]
            if not allowed(choice, state):
                fallback = rule_route(state)
                reason = f"LLM chose {choice} (not allowed now); rule route -> {fallback}"
                choice = fallback

    if choice in WORKERS:
        visits[choice] = visits.get(choice, 0) + 1
    return {**update, "next_agent": choice, "routing_reason": reason, "agent_visits": visits}


def route_after_supervisor(state: AgentState) -> str:
    choice = state["next_agent"]
    return FINALIZE if choice == FINISH else choice


ROUTE_MAP = {
    INTAKE: INTAKE,
    TRIAGE: TRIAGE,
    KNOWLEDGE: KNOWLEDGE,
    SCHEDULING: SCHEDULING,
    ESCALATION: ESCALATION,
    FINALIZE: FINALIZE,
}
