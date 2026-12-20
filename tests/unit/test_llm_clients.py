from typing import Literal

import pytest
from pydantic import BaseModel

from app.llm import clients
from app.llm.clients import (
    FatalLLMError,
    LLMUnavailable,
    ProviderLLMError,
    RawResponse,
    RetryableLLMError,
    chat,
    classify_status,
    strict_json_schema,
)


class Route(BaseModel):
    next_agent: Literal["intake", "triage"]
    reason: str


class Fake:
    """Scripted provider: each call pops the next item (exception or text)."""

    def __init__(self, *script):
        self.script = list(script)
        self.calls = []

    def __call__(self, model, system, messages, schema, max_tokens, temperature):
        self.calls.append({"model": model, "system": system, "messages": messages})
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return RawResponse(item, 10, 5)


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr(clients.time, "sleep", lambda s: None)
    monkeypatch.setattr(clients, "_throttle", lambda provider: None)


def use(monkeypatch, gemini, groq):
    monkeypatch.setattr(clients, "PROVIDERS", {"gemini": gemini, "groq": groq})


MSG = [{"role": "user", "content": "hi"}]
OK = '{"next_agent": "triage", "reason": "complete record"}'


def test_primary_success(monkeypatch):
    g = Fake(OK)
    use(monkeypatch, g, Fake())
    r = chat("supervisor", "sys", MSG, schema=Route)
    assert r.parsed.next_agent == "triage" and r.provider == "gemini" and not r.fallback_used


def test_retry_then_success_on_same_provider(monkeypatch):
    g = Fake(RetryableLLMError("503"), RetryableLLMError("429"), OK)
    use(monkeypatch, g, Fake())
    assert chat("supervisor", "sys", MSG, schema=Route).provider == "gemini"
    assert len(g.calls) == 3


def test_fallback_after_retries_exhausted(monkeypatch):
    g, q = Fake(*[RetryableLLMError("503")] * 3), Fake(OK)
    use(monkeypatch, g, q)
    r = chat("supervisor", "sys", MSG, schema=Route)
    assert r.provider == "groq" and r.fallback_used and len(g.calls) == 3


def test_provider_error_falls_back_without_retry(monkeypatch):
    g, q = Fake(ProviderLLMError("401 bad key")), Fake(OK)
    use(monkeypatch, g, q)
    assert chat("supervisor", "sys", MSG, schema=Route).provider == "groq"
    assert len(g.calls) == 1


def test_fatal_400_does_not_fall_back(monkeypatch):
    q = Fake(OK)
    use(monkeypatch, Fake(FatalLLMError("400")), q)
    with pytest.raises(FatalLLMError):
        chat("supervisor", "sys", MSG, schema=Route)
    assert q.calls == []


def test_both_down_raises_unavailable(monkeypatch):
    use(monkeypatch, Fake(*[RetryableLLMError("x")] * 3), Fake(*[RetryableLLMError("y")] * 3))
    with pytest.raises(LLMUnavailable):
        chat("supervisor", "sys", MSG)


def test_schema_repair_once(monkeypatch):
    g = Fake('{"next_agent": "nope"}', OK)
    use(monkeypatch, g, Fake())
    r = chat("supervisor", "sys", MSG, schema=Route)
    assert r.parsed.reason == "complete record"
    assert "failed validation" in g.calls[1]["messages"][-1]["content"]
    assert r.input_tokens == 20  # both attempts counted


def test_schema_fails_twice_then_fallback(monkeypatch):
    use(monkeypatch, Fake("not json", "still not"), Fake(OK))
    assert chat("supervisor", "sys", MSG, schema=Route).provider == "groq"


def test_intake_routes_to_groq_first(monkeypatch):
    q = Fake("plain text")
    use(monkeypatch, Fake(), q)
    r = chat("intake", "sys", MSG)
    assert r.provider == "groq" and r.text == "plain text" and r.parsed is None


def test_phi_redacted_before_send_and_restored_after(monkeypatch):
    seen = Fake('{"next_agent": "intake", "reason": "ask [PERSON_1] for onset"}')
    use(monkeypatch, seen, Fake())
    msgs = [{"role": "user", "content": "I'm Jane Doe, call 555-123-4567, headache"}]
    r = chat("supervisor", "patient Jane Doe", msgs, schema=Route, known_names=["Jane Doe"])
    sent = seen.calls[0]["system"] + seen.calls[0]["messages"][0]["content"]
    assert "Jane" not in sent and "555-123-4567" not in sent and "headache" in sent
    assert r.parsed.reason == "ask Jane Doe for onset"


@pytest.mark.parametrize(
    "code,kind",
    [
        (400, FatalLLMError),
        (422, FatalLLMError),
        (429, RetryableLLMError),
        (503, RetryableLLMError),
        (None, RetryableLLMError),
        (401, ProviderLLMError),
        (404, ProviderLLMError),
    ],
)
def test_classify_status(code, kind):
    assert isinstance(classify_status(code, Exception("e")), kind)


def test_strict_schema_requires_all_and_keeps_field_named_title():
    class Inner(BaseModel):
        value: float

    class Out(BaseModel):
        title: str
        note: str | None = None
        items: list[Inner]

    s = strict_json_schema(Out)
    assert set(s["required"]) == {"title", "note", "items"}
    assert s["additionalProperties"] is False
    assert "title" in s["properties"]
    inner = s["$defs"]["Inner"]
    assert inner["required"] == ["value"] and inner["additionalProperties"] is False
    assert "default" not in s["properties"]["note"]


def test_strict_schema_rejects_free_dicts():
    class Bad(BaseModel):
        vitals: dict[str, float]

    with pytest.raises(ValueError, match="free-form"):
        strict_json_schema(Bad)


def test_c1_control_characters_from_the_model_are_removed(monkeypatch):
    # Gemini sometimes emits U+0080-U+009F instead of a symbol like the degree sign; they render as boxes
    use(
        monkeypatch,
        Fake('{"next_agent": "intake", "reason": "fever of 40 \\u0090C \u0086noted"}'),
        Fake(),
    )
    r = chat("supervisor", "s", [{"role": "user", "content": "u"}], schema=Route)
    assert r.parsed.reason == "fever of 40 C noted"
    assert not any("\x80" <= ch <= "\x9f" for ch in r.text)
