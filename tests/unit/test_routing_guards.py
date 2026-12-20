"""Golden routing cases tagged `guard` must be decided by code, never by the LLM (CLAUDE.md rule 9a)."""

import pytest

from app.graph.nodes import supervisor as sup
from app.llm import clients
from tests.evals.routing_cases import load_cases, to_state

GUARD_CASES = [c for c in load_cases() if "guard" in c["tags"]]


@pytest.mark.parametrize("case", GUARD_CASES, ids=[c["id"] for c in GUARD_CASES])
def test_guard_cases_route_without_llm(case, monkeypatch):
    def no_llm(*a, **k):
        raise AssertionError("LLM called for a case code must decide")

    monkeypatch.setattr(clients, "chat", no_llm)
    out = sup.supervisor(to_state(case["state"]))
    assert out["next_agent"] == case["expected"], out["routing_reason"]


def test_knowledge_is_not_rerun_after_the_answer_was_delivered(monkeypatch):
    """The patient got the approved answer; with no new question the LLM's `knowledge` pick must not
    draft the same answer again (seen live: a second approval card for the same question)."""
    from tests.fakes import route, use_llm

    case = next(c for c in load_cases() if c["id"] == "f03")  # booked, last message is the answer
    use_llm(monkeypatch, supervisor=[route("knowledge")])
    out = sup.supervisor(to_state(case["state"]))
    assert out["next_agent"] == "FINISH", out["routing_reason"]


def test_knowledge_still_allowed_for_a_new_patient_question(monkeypatch):
    from tests.fakes import route, use_llm

    case = next(
        c for c in load_cases() if c["id"] == "k01"
    )  # last message is the patient's question
    use_llm(monkeypatch, supervisor=[route("knowledge")])
    assert sup.supervisor(to_state(case["state"]))["next_agent"] == "knowledge"
