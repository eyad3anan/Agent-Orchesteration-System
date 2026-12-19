"""End-to-end demo with real LLMs, Postgres checkpoints and Chroma (Phase 4 check).

    uv run python -m app.graph.demo                 # routine headache case
    uv run python -m app.graph.demo --scenario emergency

The patient side is scripted; every approval is auto-approved and printed, as a clinician would see it.
Needs: docker compose up -d, alembic upgrade head, app.memory.setup, seed_knowledge, seed_slots.
"""

import argparse
import json
import uuid

from langgraph.types import Command
from sqlalchemy.dialects.postgresql import insert

from app.graph.builder import build_graph, new_message_input, run_config
from app.memory.checkpointer import get_checkpointer
from app.memory.models import Patient, get_engine

SCENARIOS = {
    "routine": [
        "Hi, I've had a headache since yesterday morning.",
        "It's about a 5 out of 10, a dull pressure across my forehead. No fever, no vision changes.",
        "I'm 34. No other symptoms, I just want to see someone this week, afternoons are better.",
        "Nothing else, thanks.",
    ],
    "emergency": ["I have crushing chest pain spreading to my left arm and I'm sweating a lot."],
}


def ensure_demo_patient(patient_id: str) -> None:
    with get_engine().begin() as conn:
        conn.execute(
            insert(Patient)
            .values(patient_id=patient_id, display_name="Alex Demo")
            .on_conflict_do_nothing(index_elements=["patient_id"])
        )


def show(title: str, payload) -> None:
    print(f"\n=== {title} ===")
    print(json.dumps(payload, indent=2, default=str)[:1500])


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--scenario", choices=list(SCENARIOS), default="routine")
    args = parser.parse_args()

    patient_id, thread_id = "pt_demo", str(uuid.uuid4())
    ensure_demo_patient(patient_id)
    graph = build_graph(get_checkpointer())
    cfg = run_config(thread_id)
    replies = list(SCENARIOS[args.scenario])
    print(f"thread_id={thread_id}")

    graph.invoke(new_message_input(thread_id, patient_id, replies.pop(0)), cfg)
    for _ in range(20):  # safety stop for the demo loop
        snap = graph.get_state(cfg)
        values = snap.values
        last = values["messages"][-1]
        if last.type == "ai":
            print(f"\nASSISTANT: {last.content}")
        if snap.interrupts:
            pending = snap.interrupts[0].value
            show(
                f"APPROVAL REQUIRED: {pending['action']} ({pending['priority']})",
                pending["proposal"],
            )
            print("-> clinician approves")
            graph.invoke(Command(resume={"decision": "approved", "reviewer_id": "demo_nurse"}), cfg)
        elif values.get("status") == "awaiting_patient" and replies:
            text = replies.pop(0)
            print(f"\nPATIENT: {text}")
            graph.invoke(new_message_input(thread_id, patient_id, text), cfg)
        else:
            break

    values = graph.get_state(cfg).values
    show(
        "FINAL STATE",
        {
            "status": values.get("status"),
            "symptom_record": values.get("symptom_record"),
            "red_flags": values.get("red_flags"),
            "triage": values.get("triage"),
            "booking": values.get("booking"),
            "approvals": [(a["action"], a["decision"]) for a in values.get("approvals", [])],
            "token_usage": values.get("token_usage"),
            "errors": values.get("errors"),
        },
    )


if __name__ == "__main__":
    main()
