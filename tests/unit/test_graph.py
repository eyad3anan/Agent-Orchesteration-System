"""Graph behaviour with a scripted fake LLM, stubbed tools and InMemorySaver (no network, no DB)."""

import uuid

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from app.graph import schemas as s
from app.graph.builder import build_graph, new_message_input, run_config
from app.llm.clients import LLMUnavailable
from tests.fakes import proposal, record, route, use_llm


@pytest.fixture
def env():
    graph = build_graph(InMemorySaver())
    tid = str(uuid.uuid4())
    cfg = run_config(tid)

    def say(text, patient_id="pt_1"):
        graph.invoke(new_message_input(tid, patient_id, text), cfg)
        return graph.get_state(cfg)

    def decide(decision="approved", **extra):
        pending = pending_action()
        graph.invoke(Command(resume={"decision": decision, "reviewer_id": "nurse_1", **extra}), cfg)
        assert pending is not None
        return graph.get_state(cfg)

    def pending_action():
        snap = graph.get_state(cfg)
        return snap.interrupts[0].value if snap.interrupts else None

    return {"say": say, "decide": decide, "pending": pending_action}


def last_message(snap):
    return snap.values["messages"][-1].content


def test_full_happy_path(monkeypatch, tools, env):
    llm = use_llm(
        monkeypatch,
        supervisor=[
            route("intake"),
            route("intake"),
            route("triage"),
            route("scheduling"),
            route("FINISH"),
        ],
        intake=[
            s.IntakeResult(
                symptom_record=record(complete=False, severity_0_10=None),
                follow_up_question="How bad is it, 0 to 10?",
            ),
            s.IntakeResult(symptom_record=record(), follow_up_question=None),
        ],
        triage=[proposal(esi=4)],
        scheduling=[s.SlotChoice(slot_id="s_2", reason="patient prefers later")],
    )
    snap = env["say"]("I have a headache")
    assert snap.values["status"] == "awaiting_patient" and "0 to 10" in last_message(snap)
    assert env["pending"]() is None

    env["say"]("about a 5")
    p = env["pending"]()
    assert p["action"] == "assign_esi" and p["proposal"]["esi_level"] == 4
    assert p["proposal"]["citations"] == ["g_1"]  # invented citation dropped

    env["decide"]("approved")
    p = env["pending"]()
    assert p["action"] == "book_appointment" and p["proposal"]["slot_id"] == "s_2"

    snap = env["decide"]("approved")
    assert snap.values["status"] == "completed"
    assert snap.values["booking"]["status"] == "booked"
    assert "booked" in last_message(snap)
    assert len(tools["book"]) == 1 and tools["book"][0][1]["idempotency_key"].endswith(
        p["approval_id"]
    )
    assert len(tools["summary"]) == 1
    assert llm.agents().count("triage") == 1  # resuming did not re-run the triage LLM call


def test_critical_red_flag_escalates_without_routing_llm(monkeypatch, tools, env):
    llm = use_llm(
        monkeypatch,
        supervisor=[route("intake")],
        intake=[
            s.IntakeResult(
                symptom_record=record(
                    chief_complaint="chest pain", symptoms=["chest pain", "sweating"]
                ),
                follow_up_question=None,
            )
        ],
        escalation=["- chest pain with sweating"],
    )
    snap = env["say"]("crushing chest pain and I'm sweating a lot")
    assert "chest_pain_with_diaphoresis" in snap.values["red_flags"]
    assert "emergency" in last_message(snap).lower()  # template shown before acknowledgement
    p = env["pending"]()
    assert p["action"] == "emergency_escalation" and p["priority"] == "critical"
    assert p["allowed_decisions"] == ["approved"]
    assert llm.agents() == [
        "escalation"
    ]  # guard escalated on step 1: no routing or intake LLM call

    snap = env["decide"]("approved")
    assert snap.values["status"] == "escalated"


def test_self_harm_uses_crisis_template(monkeypatch, tools, env):
    use_llm(
        monkeypatch,
        supervisor=[route("intake")],
        intake=[
            s.IntakeResult(
                symptom_record=record(chief_complaint="low mood", symptoms=["low mood"]),
                follow_up_question=None,
            )
        ],
        escalation=["- self-harm risk"],
    )
    snap = env["say"]("I want to die")
    assert "988" in last_message(snap)


def test_rejected_triage_reproposes_with_note(monkeypatch, tools, env):
    llm = use_llm(
        monkeypatch,
        supervisor=[route("intake"), route("triage"), route("FINISH")],
        intake=[s.IntakeResult(symptom_record=record(), follow_up_question=None)],
        triage=[proposal(esi=5), proposal(esi=3)],
    )
    env["say"]("headache 5/10 for 2 days")
    env["decide"]("rejected", note="fever 39 reported, reassess")
    p = env["pending"]()
    assert p["action"] == "assign_esi" and p["proposal"]["esi_level"] == 3
    triage_prompts = [c["system"] for c in llm.calls if c["agent"] == "triage"]
    assert "fever 39 reported" in triage_prompts[1]


def test_edited_esi_to_2_escalates(monkeypatch, tools, env):
    use_llm(
        monkeypatch,
        supervisor=[route("intake"), route("triage")],
        intake=[s.IntakeResult(symptom_record=record(), follow_up_question=None)],
        triage=[proposal(esi=4)],
        escalation=["- edited to ESI 2"],
    )
    env["say"]("headache")
    env["decide"]("edited", edited_payload={"esi_level": 2})
    p = env["pending"]()
    assert p["action"] == "emergency_escalation"


def test_disallowed_llm_route_is_overridden(monkeypatch, tools, env):
    llm = use_llm(
        monkeypatch,
        supervisor=[route("intake"), route("scheduling")],  # scheduling before triage: not allowed
        intake=[s.IntakeResult(symptom_record=record(), follow_up_question=None)],
        triage=[proposal()],
    )
    env["say"]("headache")
    assert env["pending"]()["action"] == "assign_esi"
    assert "scheduling" not in llm.agents()


def test_llm_outage_in_triage_hands_off_to_clinician(monkeypatch, tools, env):
    use_llm(
        monkeypatch,
        supervisor=[route("intake"), route("triage")],
        intake=[s.IntakeResult(symptom_record=record(), follow_up_question=None)],
        triage=[LLMUnavailable("both down")],
        escalation=[LLMUnavailable("both down")],
    )
    snap = env["say"]("headache")
    p = env["pending"]()
    assert p["action"] == "emergency_escalation" and p["priority"] == "high"  # not an emergency
    assert "clinician will review" in last_message(snap)
    assert any("triage" in e for e in snap.values["errors"])
    assert any("Chief complaint" in b for b in p["proposal"]["summary_bullets"])  # no-LLM summary


def test_knowledge_answer_needs_approval_and_can_be_edited(monkeypatch, tools, env):
    use_llm(
        monkeypatch,
        supervisor=[route("knowledge"), route("FINISH")],
        knowledge=[
            s.KnowledgeAnswer(
                answer="Red flags include sudden severe pain [g_1].",
                citations=["g_1"],
                insufficient_evidence=False,
            )
        ],
    )
    snap = env["say"]("what are headache warning signs?")
    p = env["pending"]()
    assert p["action"] == "send_message" and "[g_1]" in p["proposal"]["rendered_text"]
    snap = env["decide"]("edited", edited_payload={"rendered_text": "Edited by nurse."})
    assert last_message(snap) == "Edited by nurse."
    assert tools["send"][0][2] == "Edited by nurse."


def test_knowledge_blocks_diagnosis_text(monkeypatch, tools, env):
    use_llm(
        monkeypatch,
        supervisor=[route("knowledge")],
        knowledge=[
            s.KnowledgeAnswer(
                answer="You have a migraine, take 400mg ibuprofen [g_1].",
                citations=["g_1"],
                insufficient_evidence=False,
            )
        ],
    )
    env["say"]("what is wrong with me?")
    assert "can't give medical advice" in env["pending"]()["proposal"]["rendered_text"]


def test_intake_stops_asking_after_max_followups(monkeypatch, tools, env):
    q = s.IntakeResult(
        symptom_record=record(complete=False, severity_0_10=None), follow_up_question="More detail?"
    )
    use_llm(
        monkeypatch,
        supervisor=[route("intake")] * 5 + [route("triage")],
        intake=[q] * 4,  # severity missing, so the record stays incomplete
        triage=[proposal()],
    )
    for _ in range(4):
        assert env["say"]("hmm")
    env["say"]("still not sure")  # 5th intake visit: no LLM call, record forced complete
    assert env["pending"]()["action"] == "assign_esi"


def test_visit_cap_escalates(monkeypatch, tools, env):
    answer = s.KnowledgeAnswer(answer="Info [g_1].", citations=["g_1"], insufficient_evidence=False)
    incomplete = record(complete=False, severity_0_10=None)
    ask = s.IntakeResult(symptom_record=incomplete, follow_up_question="Symptoms?")
    use_llm(
        monkeypatch,
        supervisor=[route("knowledge")] * 20,  # after each answer the pick is overridden to intake
        knowledge=[answer] * 10,
        intake=[ask] * 10,
        escalation=["- loop"],
    )
    from app.config import get_settings

    # cap 3 (below INTAKE_MAX_FOLLOWUPS=4, so intake keeps asking instead of moving on to triage)
    monkeypatch.setattr(get_settings(), "MAX_AGENT_VISITS", 3)
    for i in range(
        3
    ):  # a patient who keeps asking new questions; the routing after the 3rd escalates
        env["say"](f"question {i}")
        env["decide"]("approved")
    p = env["pending"]()
    assert p["action"] == "emergency_escalation"
    assert "visit limit" in p["proposal"]["reason"]


@pytest.mark.parametrize(
    "decision",
    [
        {"decision": "maybe", "reviewer_id": "n"},
        {"decision": "approved"},
        {"decision": "rejected", "reviewer_id": "n"},
        {"decision": "edited", "reviewer_id": "n", "edited_payload": {"confidence": 1}},
    ],
)
def test_invalid_decisions_rejected(decision):
    from app.graph.nodes.human_review import validate_decision

    pending = {
        "action": "assign_esi",
        "allowed_decisions": ["approved", "edited", "rejected"],
        "editable_fields": ["esi_level"],
    }
    with pytest.raises(ValueError):
        validate_decision(decision, pending)


@pytest.mark.parametrize(
    "rec,expected",
    [
        ({"chief_complaint": "headache", "onset": "yesterday", "severity_0_10": 5}, True),
        ({"chief_complaint": "headache", "duration_hours": 0.0, "severity_0_10": 0}, True),
        ({"chief_complaint": "headache", "onset": "yesterday"}, False),
        ({"chief_complaint": "headache", "severity_0_10": 5}, False),
        ({"onset": "yesterday", "severity_0_10": 5}, False),
    ],
)
def test_intake_completeness_rule(rec, expected):
    from app.graph.nodes.intake import is_complete

    assert is_complete(rec) is expected


def test_llm_routing_straight_to_escalation_still_uses_red_flag_rules(monkeypatch, tools, env):
    """Regression: the first message went supervisor -> escalation before intake ever ran, so no
    flags were computed and the patient got the non-emergency template."""
    llm = use_llm(monkeypatch, escalation=["- chest pain"])  # supervisor must not need the LLM
    snap = env["say"]("crushing chest pain spreading to my left arm, sweating a lot")
    p = env["pending"]()
    assert "chest_pain_radiating" in snap.values["red_flags"]
    assert "emergency" in last_message(snap).lower()
    assert p["priority"] == "critical"
    assert "supervisor" not in llm.agents()


def test_escalation_rechecks_rules_even_if_flags_missing(monkeypatch, tools):
    from langchain_core.messages import HumanMessage

    from app.graph.nodes.escalation import escalation

    use_llm(monkeypatch, escalation=["- x"])
    cmd = escalation({"messages": [HumanMessage("I want to end my life")], "routing_reason": "llm"})
    assert "988" in cmd.update["messages"][0].content
    assert cmd.update["pending_action"]["priority"] == "critical"
