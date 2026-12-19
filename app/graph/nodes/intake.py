"""Intake: structure the patient's words into a SymptomRecord, one follow-up question at a time.
Asking a question ENDS the run; the patient's answer starts the next run on the same thread."""

from typing import Literal

from langchain_core.messages import AIMessage
from langgraph.types import Command

from app.config import get_settings
from app.graph.nodes import INTAKE, SUPERVISOR
from app.graph.nodes.common import (
    end_run,
    escalate_on_failure,
    patient_text,
    patient_turns,
    to_json,
    usage,
)
from app.graph.schemas import IntakeResult
from app.graph.state import AgentState
from app.llm import clients
from app.llm.prompts import load_prompt, render
from app.safety.guardrails import safe_patient_text
from app.tools import clinical
from app.tools.red_flags import check_red_flags, is_critical


def _merge_flags(existing: list[str], new: list[str]) -> list[str]:
    return list(dict.fromkeys([*existing, *new]))


def is_complete(record: dict) -> bool:
    """PRD: chief complaint, onset or duration, and severity are enough to triage."""
    has_timing = bool(record.get("onset")) or record.get("duration_hours") is not None
    return (
        bool(record.get("chief_complaint"))
        and has_timing
        and record.get("severity_0_10") is not None
    )


def intake(state: AgentState) -> Command[Literal["supervisor", "escalation", "__end__"]]:
    pid = state.get("patient_id")
    update: dict = {}
    history = state.get("patient_history_summary")
    if history is None:
        history = clinical.recall_patient_history(pid) or ""
        update["patient_history_summary"] = history

    record = dict(state.get("symptom_record") or {})
    questions_asked = (state.get("agent_visits") or {}).get(INTAKE, 1) - 1
    question = None

    if questions_asked >= get_settings().INTAKE_MAX_FOLLOWUPS:
        record["complete"] = True  # stop asking; triage works with what we have
    else:
        try:
            result = clients.chat(
                "intake",
                render(
                    load_prompt("intake"),
                    patient_history_summary=history or "none",
                    current_record=to_json(record),
                ),
                patient_turns(state),
                schema=IntakeResult,
                known_names=clinical.patient_names(pid),
            )
        except clients.LLMUnavailable as e:
            return escalate_on_failure("intake", e)
        out = result.parsed
        update["token_usage"] = usage(state, result)
        record = out.symptom_record.model_dump(exclude={"vitals"})
        record["vitals"] = {v.name: v.value for v in out.symptom_record.vitals}
        if record.get("severity_0_10") is not None:
            record["severity_0_10"] = max(0, min(10, record["severity_0_10"]))
        question = out.follow_up_question

    if is_complete(record):
        record["complete"] = True  # PRD rule, enforced in code: the LLM tends to keep asking

    flags = _merge_flags(state.get("red_flags") or [], check_red_flags(record, patient_text(state)))
    if any(is_critical(f) for f in flags) or not question:
        record["complete"] = (
            True  # emergencies skip further questions; no question = nothing to ask
        )
    update |= {"symptom_record": record, "red_flags": flags}

    if not record.get("complete"):
        text = safe_patient_text(question, state.get("thread_id", ""))
        return end_run(update | {"messages": [AIMessage(text)], "status": "awaiting_patient"})
    return Command(goto=SUPERVISOR, update=update)
