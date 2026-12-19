"""Shared test doubles (docs/EVALS_AND_TESTING.md): scripted LLM + canned tool data."""

from app.graph import schemas as s
from app.llm import clients
from app.llm.clients import LLMResult

CHUNKS = [
    {
        "chunk_id": "g_1",
        "text": "Headache red flags ...",
        "source": "headache.md",
        "section": "Red flags",
        "score": 0.8,
    }
]
SLOTS = [
    {"slot_id": "s_1", "start": "2026-12-20T09:00:00+00:00", "clinician": "Clinician A (demo)"},
    {"slot_id": "s_2", "start": "2026-12-20T10:00:00+00:00", "clinician": "Clinician B (demo)"},
]


def record(complete=True, **kw):
    base = dict(
        chief_complaint="headache",
        onset="2 days ago",
        duration_hours=48.0,
        severity_0_10=5,
        age_years=34.0,
        symptoms=["headache"],
        vitals=[],
        history=[],
        complete=complete,
    )
    return s.SymptomRecordOut(**(base | kw))


def route(agent):
    return s.RouteDecision(next_agent=agent, reason="test")


def proposal(esi=4):
    return s.TriageProposalOut(
        esi_level=esi,
        rationale="mild [g_1]",
        red_flags=[],
        citations=["g_1", "bogus"],
        confidence=0.8,
    )


class FakeLLM:
    """Per-agent queues of outputs: a pydantic object, a str, or an exception to raise."""

    def __init__(self, **script):
        self.script = {k: list(v) for k, v in script.items()}
        self.calls = []

    def __call__(self, agent, system, messages, schema=None, known_names=(), **kw):
        self.calls.append({"agent": agent, "system": system, "messages": messages})
        queue = self.script.get(agent)
        if not queue:
            raise AssertionError(f"unexpected LLM call for {agent}")
        item = queue.pop(0)
        if isinstance(item, BaseException):
            raise item
        text = item if isinstance(item, str) else item.model_dump_json()
        return LLMResult(
            text, None if isinstance(item, str) else item, "gemini", "fake", 10, 5, False
        )

    def agents(self):
        return [c["agent"] for c in self.calls]


def use_llm(monkeypatch, **script):
    fake = FakeLLM(**script)
    monkeypatch.setattr(clients, "chat", fake)
    return fake
