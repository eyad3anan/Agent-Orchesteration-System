"""Output guardrails for LLM text shown to patients (docs/GUARDRAILS_AND_SAFETY.md §4)."""

import re

import structlog

log = structlog.get_logger()

_BLOCKED = [
    (
        "diagnosis",
        re.compile(
            r"\b(you(?: have| have got|'ve got|'ve| are suffering from| definitely have| probably have)\b"
            r"(?! (been|had|noticed|mentioned|said|described|told|shared|felt|any)\b)|"
            r"your diagnosis is|you are diagnosed|this is (definitely|clearly|certainly) (a|an)?)\b",
            re.I,
        ),
    ),
    (
        "dose",
        re.compile(r"\b\d+(\.\d+)?\s?(mg|mcg|µg|g|ml|mL|units?|tablets?|pills?|capsules?)\b", re.I),
    ),
    (
        "dose",
        re.compile(
            r"\b(take|use|double|increase|stop taking)\s+(\w+\s+){0,3}(dose|pills?|tablets?|medication)\b",
            re.I,
        ),
    ),
    (
        "reassurance",
        re.compile(
            r"\b(nothing (to worry about|serious)|don'?t worry|you('re| are) (fine|okay|ok)|"
            r"it'?s (nothing|not serious)|no need to see a doctor)\b",
            re.I,
        ),
    ),
]

SAFE_FALLBACK = (
    "Thanks for sharing that. I can't give medical advice, but a clinician will review your "
    "information. If your symptoms get worse, please seek urgent care or call your local emergency number."
)


def check_patient_output(text: str) -> tuple[bool, str | None]:
    """(ok, reason). Blocks diagnosis claims, medication doses/instructions and false reassurance.
    Diagnosis wording is only checked in statements: "Do you have a fever?" is a question, not a claim."""
    statements = " ".join(
        s for s in re.split(r"(?<=[.!?])\s+", text) if not s.rstrip().endswith("?")
    )
    for reason, rx in _BLOCKED:
        if rx.search(statements if reason == "diagnosis" else text):
            return False, reason
    return True, None


def safe_patient_text(text: str, thread_id: str = "") -> str:
    ok, reason = check_patient_output(text)
    if ok:
        return text
    log.warning("guardrail_blocked", thread_id=thread_id, reason=reason)
    return SAFE_FALLBACK
