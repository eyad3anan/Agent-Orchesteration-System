"""Read-only clinical tools over long-term memory, plus the patient-name lookup used for redaction."""

import structlog
from sqlalchemy import select

from app.llm.clients import LLMUnavailable
from app.memory import vector_store
from app.memory.models import Patient, get_engine

log = structlog.get_logger()


def lookup_guideline(query: str, k: int = 5, where: dict | None = None) -> list[dict]:
    """Guideline chunks; [] if embeddings are unavailable (the caller then has no evidence to cite)."""
    try:
        return vector_store.query_guidelines(query, k=k, where=where)
    except LLMUnavailable as e:
        log.warning("guideline_lookup_failed", error=str(e)[:200])
        return []


def recall_patient_history(patient_id: str | None) -> str | None:
    if not patient_id:
        return None
    rows = vector_store.recall_patient_history(patient_id)
    return "\n".join(f"- {r['summary']}" for r in rows[:3]) or None


def save_patient_summary(
    patient_id: str | None, thread_id: str, summary: str, esi: int | None
) -> None:
    if not patient_id:
        return
    try:
        vector_store.save_patient_summary(patient_id, thread_id, summary, esi)
    except LLMUnavailable as e:  # losing a recall summary must not fail the visit
        log.warning("patient_summary_not_saved", thread_id=thread_id, error=str(e)[:200])


def patient_names(patient_id: str | None) -> list[str]:
    """Known names for this patient, so redaction removes them even when NER misses."""
    if not patient_id:
        return []
    with get_engine().connect() as conn:
        name = conn.execute(
            select(Patient.display_name).where(Patient.patient_id == patient_id)
        ).scalar()
    return [name] if name else []
