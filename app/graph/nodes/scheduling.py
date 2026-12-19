"""Scheduling: propose a slot inside the approved ESI window. Booking happens only in
human_review after approval (HITL H2)."""

from typing import Literal

from langchain_core.messages import AIMessage
from langgraph.types import Command

from app.graph.nodes import HUMAN_REVIEW, SUPERVISOR
from app.graph.nodes.common import approved_esi, new_approval_id, patient_text, to_json, usage
from app.graph.schemas import SlotChoice
from app.graph.state import AgentState, PendingAction
from app.llm import clients
from app.llm.prompts import load_prompt, render
from app.tools import scheduling as sched

NO_SLOTS = (
    "We couldn't find an open appointment in the time your care team needs. "
    "A staff member will contact you to arrange one."
)


def scheduling(state: AgentState) -> Command[Literal["supervisor", "human_review"]]:
    esi = approved_esi(state)
    slots = sched.find_available_slots(esi)
    if not slots:
        return Command(
            goto=SUPERVISOR,
            update={"booking": {"status": "no_slots"}, "messages": [AIMessage(NO_SLOTS)]},
        )

    update: dict = {}
    reason = "earliest available slot in the required window"
    chosen = slots[0]
    try:
        result = clients.chat(
            "scheduling",
            render(
                load_prompt("scheduling"),
                esi_level=esi,
                slots=to_json(slots),
                preferences=patient_text(state, last_only=True) or "none",
            ),
            [{"role": "user", "content": "Choose a slot as JSON."}],
            schema=SlotChoice,
        )
        update["token_usage"] = usage(state, result)
        picked = next((s for s in slots if s["slot_id"] == result.parsed.slot_id), None)
        if picked:
            chosen, reason = picked, result.parsed.reason
    except clients.LLMUnavailable:
        pass  # picking the earliest valid slot is safe: a human approves it anyway

    proposal = {**chosen, "urgency": esi, "reason": reason}
    pending = PendingAction(
        approval_id=new_approval_id(),
        action="book_appointment",
        priority="normal",
        proposal=proposal,
        context={"patient_id": state.get("patient_id"), "available": slots},
        allowed_decisions=["approved", "edited", "rejected"],
        editable_fields=["slot_id"],
    )
    return Command(
        goto=HUMAN_REVIEW,
        update=update
        | {"proposed_slot": proposal, "pending_action": pending, "status": "awaiting_approval"},
    )
