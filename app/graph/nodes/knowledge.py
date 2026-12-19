"""Clinical knowledge: answer a general question ONLY from retrieved guideline chunks, with
citations. The answer is patient-facing, so it goes to human_review (HITL H3) before sending."""

from typing import Literal

from langgraph.types import Command

from app.graph.nodes import HUMAN_REVIEW
from app.graph.nodes.common import escalate_on_failure, new_approval_id, patient_text, usage
from app.graph.nodes.triage import format_chunks
from app.graph.schemas import KnowledgeAnswer
from app.graph.state import AgentState, PendingAction
from app.llm import clients
from app.llm.prompts import load_prompt, render
from app.safety.guardrails import safe_patient_text
from app.tools import clinical

NO_EVIDENCE = (
    "I couldn't find information about that in our clinical guidelines. "
    "A clinician can help answer this question."
)


def knowledge(state: AgentState) -> Command[Literal["human_review", "escalation"]]:
    question = patient_text(state, last_only=True)
    chunks = clinical.lookup_guideline(question)
    update: dict = {"retrieved_context": chunks}
    answer, citations = NO_EVIDENCE, []

    if chunks:
        try:
            result = clients.chat(
                "knowledge",
                render(load_prompt("knowledge"), question=question, chunks=format_chunks(chunks)),
                [{"role": "user", "content": "Answer as JSON."}],
                schema=KnowledgeAnswer,
                known_names=clinical.patient_names(state.get("patient_id")),
            )
        except clients.LLMUnavailable as e:
            return escalate_on_failure("knowledge", e)
        update["token_usage"] = usage(state, result)
        out = result.parsed
        ids = {c["chunk_id"] for c in chunks}
        citations = [c for c in out.citations if c in ids]
        # shortcut: no retry on bad citations, we fall back to "no evidence"; add one retry if evals show misses
        if not out.insufficient_evidence and citations:
            answer = out.answer

    text = safe_patient_text(answer, state.get("thread_id", ""))
    pending = PendingAction(
        approval_id=new_approval_id(),
        action="send_message",
        priority="normal",
        proposal={"template_id": "knowledge_answer", "rendered_text": text, "citations": citations},
        context={
            "question": question,
            "retrieved": [{"chunk_id": c["chunk_id"], "source": c["source"]} for c in chunks],
        },
        allowed_decisions=["approved", "edited", "rejected"],
        editable_fields=["rendered_text"],
    )
    return Command(
        goto=HUMAN_REVIEW,
        update=update | {"pending_action": pending, "status": "awaiting_approval"},
    )
