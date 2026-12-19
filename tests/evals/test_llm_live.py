"""Live smoke tests against real Gemini + Groq. Run: uv run pytest tests/evals -m evals"""

from typing import Literal

import pytest
from pydantic import BaseModel

from app.config import get_settings
from app.llm import clients
from app.llm.clients import chat, embed

pytestmark = pytest.mark.evals


class Item(BaseModel):
    name: str
    value: float


class Decision(BaseModel):
    next_agent: Literal["intake", "triage", "knowledge", "scheduling", "escalation", "FINISH"]
    reason: str
    note: str | None = None
    vitals: list[Item]


SYSTEM = "Route the case. Return JSON only."
MSG = [
    {
        "role": "user",
        "content": "Record complete: headache 6/10 for 2 days, HR 88, temp 37.2. No triage yet.",
    }
]


@pytest.mark.parametrize("agent", ["escalation", "intake"])  # gemini-first and groq-first
def test_structured_output_each_primary(agent):
    r = chat(agent, SYSTEM, MSG, schema=Decision)
    assert r.parsed.next_agent in Decision.model_fields["next_agent"].annotation.__args__
    assert r.input_tokens > 0
    if (
        r.fallback_used
    ):  # free tiers have real outages; a fallback is correct behaviour, not a failure
        pytest.xfail(f"primary for {agent} unavailable, served by {r.provider}")
    assert r.provider == clients.ROUTES[agent][0][0]


def test_fallback_on_unknown_model(monkeypatch):
    monkeypatch.setattr(get_settings(), "GEMINI_MODEL", "gemini-does-not-exist")
    r = chat("supervisor", SYSTEM, MSG, schema=Decision)
    assert r.provider == "groq" and r.fallback_used


def test_embeddings_dimension():
    v = embed(["chest pain", "fever"], "RETRIEVAL_DOCUMENT")
    assert len(v) == 2 and len(v[0]) == len(v[1]) > 100
