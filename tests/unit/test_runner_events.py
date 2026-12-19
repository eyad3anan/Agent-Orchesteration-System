"""events_from_update: graph `updates` stream chunk -> event dicts (no PHI in node_update)."""

from langchain_core.messages import AIMessage, HumanMessage

from app.workers.runner import events_from_update


def test_supervisor_chunk_emits_routing_then_node_update():
    chunk = {"supervisor": {"next_agent": "triage", "routing_reason": "complete", "step_count": 2}}
    assert events_from_update(chunk) == [
        {
            "type_": "routing",
            "node": "supervisor",
            "data": {"next_agent": "triage", "reason": "complete"},
        },
        {
            "type_": "node_update",
            "node": "supervisor",
            "data": {"fields": ["next_agent", "routing_reason", "step_count"]},
        },
    ]


def test_node_update_lists_field_names_only():
    chunk = {"intake": {"symptom_record": {"chief_complaint": "secret"}, "red_flags": []}}
    (event,) = events_from_update(chunk)
    assert event["data"] == {"fields": ["red_flags", "symptom_record"]}
    assert "secret" not in str(event)


def test_new_assistant_messages_are_emitted_and_patient_messages_are_not():
    chunk = {
        "intake": {
            "messages": [HumanMessage("hi"), AIMessage("How bad is it?")],
            "status": "awaiting_patient",
        }
    }
    types = [(e["type_"], e["data"]) for e in events_from_update(chunk)]
    assert ("assistant_message", {"content": "How bad is it?"}) in types
    assert not any(d.get("content") == "hi" for _, d in types)


def test_escalation_emits_escalated_with_severity():
    chunk = {
        "escalation": {
            "messages": [AIMessage("Please seek emergency care now.")],
            "red_flags": ["chest_pain_radiating"],
            "pending_action": {"priority": "critical"},
        }
    }
    escalated = [e for e in events_from_update(chunk) if e["type_"] == "escalated"]
    assert escalated == [
        {
            "type_": "escalated",
            "node": "escalation",
            "data": {"severity": "critical", "red_flags": ["chest_pain_radiating"]},
        }
    ]


def test_interrupt_and_empty_chunks():
    assert events_from_update({"__interrupt__": ("x",)}) == []
    assert events_from_update({"finalize": None}) == [
        {"type_": "node_update", "node": "finalize", "data": {"fields": []}}
    ]
