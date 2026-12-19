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
