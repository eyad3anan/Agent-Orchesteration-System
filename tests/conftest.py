import os
from pathlib import Path

import pytest

# Unit tests must run without a real .env (e.g. in CI). Env vars beat .env in pydantic-settings,
# so only set placeholders when there is no .env, or they would shadow real keys in evals.
if not (Path(__file__).resolve().parents[1] / ".env").exists():
    os.environ.setdefault("GEMINI_API_KEY", "test-gemini")
    os.environ.setdefault("GROQ_API_KEY", "test-groq")


@pytest.fixture
def tools(monkeypatch):
    """Stub every tool that would hit Chroma/Gemini or the clinic tables; records side effects."""
    from app.tools import clinical
    from app.tools import scheduling as sched
    from tests.fakes import CHUNKS, SLOTS

    calls = {"book": [], "send": [], "summary": []}
    monkeypatch.setattr(clinical, "lookup_guideline", lambda q, k=5, where=None: CHUNKS)
    monkeypatch.setattr(clinical, "recall_patient_history", lambda pid: None)
    monkeypatch.setattr(clinical, "patient_names", lambda pid: [])
    monkeypatch.setattr(clinical, "save_patient_summary", lambda *a: calls["summary"].append(a))
    monkeypatch.setattr(sched, "find_available_slots", lambda esi: SLOTS)
    monkeypatch.setattr(sched, "book_appointment", lambda *a, **kw: calls["book"].append((a, kw)))
    monkeypatch.setattr(sched, "send_patient_message", lambda *a: calls["send"].append(a))
    return calls
