"""The ONLY module that talks to LLM providers (CLAUDE.md rule 3).

chat(): redact PHI -> call primary (retry 429/5xx/timeouts) -> fall back to the other provider
-> validate structured output (one repair attempt) -> restore PHI tokens in the output.
See docs/GUARDRAILS_AND_SAFETY.md §6 and docs/AGENT_SPECS.md for the per-agent routes.
"""

import random
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

import structlog
from pydantic import BaseModel, ValidationError

from app.config import get_settings
from app.safety.redaction import Redactor

log = structlog.get_logger()

# agent -> [(provider, settings attr holding the model id)], primary first
ROUTES: dict[str, list[tuple[str, str]]] = {
    "supervisor": [("gemini", "GEMINI_MODEL"), ("groq", "GROQ_MODEL")],
    "triage": [("gemini", "GEMINI_MODEL"), ("groq", "GROQ_MODEL")],
    "knowledge": [("gemini", "GEMINI_MODEL"), ("groq", "GROQ_MODEL")],
    "intake": [("groq", "GROQ_MODEL"), ("gemini", "GEMINI_FAST_MODEL")],
    "scheduling": [("groq", "GROQ_MODEL"), ("gemini", "GEMINI_FAST_MODEL")],
    "escalation": [("gemini", "GEMINI_FAST_MODEL"), ("groq", "GROQ_FAST_MODEL")],
    # eval only: judges the knowledge agent, so it runs on the other provider first
    "groundedness_judge": [("groq", "GROQ_FAST_MODEL"), ("gemini", "GEMINI_FAST_MODEL")],
}

RETRY_DELAYS = (1.0, 2.0)  # two retries on the same provider, then fall back
# C1 control characters (raw or JSON-escaped). Gemini sometimes emits one in place of a symbol
# such as the degree sign; they are never valid text and render as boxes for the patient.
_C1 = re.compile(r"[\x80-\x9f]|\\u00[89][0-9a-fA-F]")


class LLMUnavailable(Exception):
    """Every provider failed. Nodes catch this and the supervisor routes to escalation."""


class RetryableLLMError(Exception):
    """Transient: 429, 5xx, timeout, connection. Retry, then fall back."""


class ProviderLLMError(Exception):
    """This provider can't serve the request (bad key, unknown model, bad output). Fall back, no retry."""


class FatalLLMError(Exception):
    """400/422: our request is wrong; the other provider would fail too. Fix the bug."""


@dataclass
class RawResponse:
    text: str
    input_tokens: int
    output_tokens: int


@dataclass
class LLMResult:
    text: str
    parsed: BaseModel | None
    provider: str
    model: str
    input_tokens: int
    output_tokens: int
    fallback_used: bool


def classify_status(code: int | None, exc: Exception) -> Exception:
    if code in (400, 422):
        return FatalLLMError(str(exc))
    if code is None or code in (408, 409, 429) or code >= 500:
        return RetryableLLMError(str(exc))
    return ProviderLLMError(str(exc))


# ---------- rate limiting ----------

_last_call: dict[str, float] = {}
_lock = threading.Lock()


def _throttle(provider: str) -> None:
    # shortcut: per-process spacing; with several worker processes move this to a Redis token bucket
    s = get_settings()
    interval = 60.0 / (s.GEMINI_RPM if provider == "gemini" else s.GROQ_RPM)
    with _lock:
        wait = _last_call.get(provider, 0.0) + interval - time.monotonic()
        _last_call[provider] = time.monotonic() + max(wait, 0.0)
    if wait > 0:
        time.sleep(wait)


# ---------- providers ----------


@lru_cache
def _gemini_client():
    from google import genai
    from google.genai import types

    s = get_settings()
    return genai.Client(
        api_key=s.GEMINI_API_KEY.get_secret_value(),
        http_options=types.HttpOptions(timeout=int(s.LLM_TIMEOUT_S * 1000)),
    )


@lru_cache
def _groq_client():
    from groq import Groq

    s = get_settings()
    return Groq(api_key=s.GROQ_API_KEY.get_secret_value(), timeout=s.LLM_TIMEOUT_S, max_retries=0)


def _call_gemini(model, system, messages, schema, max_tokens, temperature) -> RawResponse:
    import httpx
    from google.genai import errors, types

    contents = [
        types.Content(
            role="model" if m["role"] == "assistant" else "user",
            parts=[types.Part(text=m["content"])],
        )
        for m in messages
    ]
    extra = (
        {
            "response_mime_type": "application/json",
            "response_json_schema": schema.model_json_schema(),
        }
        if schema
        else {}
    )
    config = types.GenerateContentConfig(
        system_instruction=system, max_output_tokens=max_tokens, temperature=temperature, **extra
    )
    try:
        r = _gemini_client().models.generate_content(model=model, contents=contents, config=config)
    except errors.APIError as e:
        raise classify_status(e.code, e) from e
    except httpx.HTTPError as e:  # timeouts / connection drops
        raise RetryableLLMError(str(e)) from e
    if not r.text:
        raise ProviderLLMError(
            f"empty response (finish: {r.candidates[0].finish_reason if r.candidates else None})"
        )
    u = r.usage_metadata
    return RawResponse(r.text, u.prompt_token_count or 0, u.candidates_token_count or 0)


def strict_json_schema(schema: type[BaseModel]) -> dict:
    """Pydantic schema -> Groq strict mode: every property required, additionalProperties false."""

    def fix(node: Any) -> None:
        if isinstance(node, list):
            for item in node:
                fix(item)
            return
        if not isinstance(node, dict):
            return
        node.pop("default", None)
        node.pop("title", None)
        if node.get("type") == "object":
            if "properties" not in node:
                raise ValueError(
                    "Groq strict mode can't express free-form dicts; use a list of models"
                )
            node["required"] = list(node["properties"])
            node["additionalProperties"] = False
        for key, value in node.items():
            if key == "properties":  # keys here are field names, not schema keywords
                for prop in value.values():
                    fix(prop)
            else:
                fix(value)

    out = schema.model_json_schema()
    fix(out)
    return out


def _call_groq(model, system, messages, schema, max_tokens, temperature) -> RawResponse:
    import groq

    kwargs = {}
    if schema:
        kwargs["response_format"] = {
            "type": "json_schema",
            "json_schema": {
                "name": schema.__name__,
                "schema": strict_json_schema(schema),
                "strict": True,
            },
        }
    try:
        r = _groq_client().chat.completions.create(
            model=model,
            messages=[{"role": "system", "content": system}, *messages],
            max_completion_tokens=max_tokens,
            temperature=temperature,
            **kwargs,
        )
    except groq.APIStatusError as e:
        raise classify_status(e.status_code, e) from e
    except groq.APIConnectionError as e:  # includes timeouts
        raise RetryableLLMError(str(e)) from e
    text = r.choices[0].message.content
    if not text:
        raise ProviderLLMError(f"empty response (finish: {r.choices[0].finish_reason})")
    return RawResponse(text, r.usage.prompt_tokens, r.usage.completion_tokens)


PROVIDERS: dict[str, Callable[..., RawResponse]] = {"gemini": _call_gemini, "groq": _call_groq}


# ---------- core ----------


def _with_retries(provider: str, fn: Callable[[], Any]) -> Any:
    for attempt in range(len(RETRY_DELAYS) + 1):
        _throttle(provider)
        try:
            return fn()
        except RetryableLLMError as e:
            if attempt == len(RETRY_DELAYS):
                raise
            delay = RETRY_DELAYS[attempt] * (1 + random.random() * 0.25)
            log.warning("llm_retry", provider=provider, attempt=attempt + 1, error=str(e)[:200])
            time.sleep(delay)


def _attempt(provider, model, system, messages, schema, redactor, max_tokens, temperature):
    call = PROVIDERS[provider]

    def once(msgs):
        return _with_retries(
            provider, lambda: call(model, system, msgs, schema, max_tokens, temperature)
        )

    raw = once(messages)
    text = _C1.sub("", redactor.restore(raw.text) if redactor else raw.text)
    if schema is None:
        return raw, text, None
    try:
        return raw, text, schema.model_validate_json(text)
    except ValidationError as e:
        log.warning("llm_schema_repair", provider=provider, error=str(e)[:300])
        repair = [
            *messages,
            {"role": "assistant", "content": raw.text},
            {
                "role": "user",
                "content": f"That output failed validation:\n{e}\nReturn only valid JSON matching the schema.",
            },
        ]
        raw2 = once(repair)
        text = _C1.sub("", redactor.restore(raw2.text) if redactor else raw2.text)
        raw2.input_tokens += raw.input_tokens
        raw2.output_tokens += raw.output_tokens
        try:
            return raw2, text, schema.model_validate_json(text)
        except ValidationError as e2:
            raise ProviderLLMError(f"schema validation failed twice: {e2}") from e2


def chat(
    agent: str,
    system: str,
    messages: list[dict[str, str]],
    schema: type[BaseModel] | None = None,
    known_names: list[str] | tuple[str, ...] = (),
    max_tokens: int = 4096,
    temperature: float = 0.2,
) -> LLMResult:
    """messages: [{"role": "user"|"assistant", "content": str}]. Raises LLMUnavailable or FatalLLMError."""
    redactor = Redactor(known_names) if get_settings().PHI_REDACTION_ENABLED else None
    if redactor:
        system = redactor.redact(system)
        messages = [{**m, "content": redactor.redact(m["content"])} for m in messages]

    errors = []
    for i, (provider, model_attr) in enumerate(ROUTES[agent]):
        model = getattr(get_settings(), model_attr)
        try:
            raw, text, parsed = _attempt(
                provider, model, system, messages, schema, redactor, max_tokens, temperature
            )
        except (RetryableLLMError, ProviderLLMError) as e:
            log.warning(
                "llm_fallback", agent=agent, provider=provider, model=model, error=str(e)[:200]
            )
            errors.append(f"{provider}: {e}")
            continue
        return LLMResult(text, parsed, provider, model, raw.input_tokens, raw.output_tokens, i > 0)
    raise LLMUnavailable("; ".join(errors))


# ---------- embeddings ----------

EMBED_BATCH = 100


def embed(texts: list[str], task_type: str) -> list[list[float]]:
    """Gemini embeddings. task_type: RETRIEVAL_DOCUMENT | RETRIEVAL_QUERY.
    No redaction here: callers embed guideline text or summaries that were already redacted."""
    import httpx
    from google.genai import errors, types

    s = get_settings()

    def batch(chunk):
        try:
            r = _gemini_client().models.embed_content(
                model=s.GEMINI_EMBEDDING_MODEL,
                contents=chunk,
                config=types.EmbedContentConfig(task_type=task_type),
            )
        except errors.APIError as e:
            raise classify_status(e.code, e) from e
        except httpx.HTTPError as e:
            raise RetryableLLMError(str(e)) from e
        return [e.values for e in r.embeddings]

    vectors: list[list[float]] = []
    for i in range(0, len(texts), EMBED_BATCH):
        try:
            vectors += _with_retries("gemini", lambda c=texts[i : i + EMBED_BATCH]: batch(c))
        except (RetryableLLMError, ProviderLLMError) as e:
            raise LLMUnavailable(f"gemini embeddings: {e}") from e
    return vectors
