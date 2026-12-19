"""Turns a compact golden_routing.jsonl case into the AgentState the supervisor sees."""

import json
from pathlib import Path

from langchain_core.messages import AIMessage, HumanMessage

DATA = Path(__file__).parent / "data/golden_routing.jsonl"


def load_cases() -> list[dict]:
    return [
        json.loads(line) for line in DATA.read_text(encoding="utf-8").splitlines() if line.strip()
    ]


def to_state(s: dict) -> dict:
    msgs = [HumanMessage(t) if role == "human" else AIMessage(t) for role, t in s["messages"]]
    return {
        "thread_id": "eval",
        "messages": msgs,
        "symptom_record": {"complete": s["complete"], "chief_complaint": s["chief_complaint"]},
        "triage": {"esi_level": s["triage_esi"], "rationale": "eval", "citations": []}
        if s["triage_esi"]
        else None,
        "approvals": [{"action": "assign_esi", "decision": s["review"]}] if s["review"] else [],
        "booking": {"status": "booked"} if s["booked"] else None,
        "red_flags": [],
        "step_count": 2,
        "agent_visits": s["agent_visits"],
        "token_usage": {},
    }
