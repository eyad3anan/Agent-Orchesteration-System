"""Helpers shared by nodes. Nodes read state with .get(): a fresh thread has almost no keys."""

import json
import uuid

from langchain_core.messages import AIMessage, HumanMessage
from langgraph.graph import END
from langgraph.types import Command

from app.graph.nodes import ESCALATION
from app.graph.state import AgentState, Approval
from app.llm.clients import LLMResult


def patient_turns(state: AgentState) -> list[dict]:
    """Conversation as provider-neutral chat messages (patient = user, system replies = assistant)."""
    turns = []
    for m in state.get("messages") or []:
        if isinstance(m, HumanMessage):
            turns.append({"role": "user", "content": str(m.content)})
        elif isinstance(m, AIMessage):
            turns.append({"role": "assistant", "content": str(m.content)})
    return turns


def patient_text(state: AgentState, last_only: bool = False) -> str:
    said = [str(m.content) for m in state.get("messages") or [] if isinstance(m, HumanMessage)]
    if last_only:
        return said[-1] if said else ""
    return "\n".join(said)


def latest_approval(state: AgentState, action: str) -> Approval | None:
    return next((a for a in reversed(state.get("approvals") or []) if a["action"] == action), None)


def approved_esi(state: AgentState) -> int | None:
    """ESI level only once a clinician approved (or edited) the current triage proposal."""
    a = latest_approval(state, "assign_esi")
    triage = state.get("triage")
    if triage and a and a["decision"] in ("approved", "edited"):
        return triage["esi_level"]
    return None


def usage(state: AgentState, result: LLMResult) -> dict[str, int]:
    totals = dict(state.get("token_usage") or {})
    totals[result.provider] = (
        totals.get(result.provider, 0) + result.input_tokens + result.output_tokens
    )
    return totals


def new_approval_id() -> str:
    return f"ap_{uuid.uuid4().hex[:12]}"


def to_json(value) -> str:
    return json.dumps(value, default=str, ensure_ascii=False)


def escalate_on_failure(node: str, error: Exception) -> Command:
    """Both providers failed: record it and hand the case to a human."""
    return Command(goto=ESCALATION, update={"errors": [f"{node}: {error}"[:500]]})


def end_run(update: dict) -> Command:
    return Command(goto=END, update=update)
