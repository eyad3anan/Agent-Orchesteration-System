"""Scheduling + patient messaging tools (mock clinic calendar in Postgres).
book_appointment and send_patient_message have side effects: call them ONLY after human approval."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert

from app.memory.audit import write_audit
from app.memory.models import Booking, Outbox, Slot, get_engine

# approved ESI -> how soon the patient must be seen (docs/AGENT_SPECS.md, Scheduling)
ESI_WINDOWS = {3: timedelta(hours=24), 4: timedelta(hours=72), 5: timedelta(days=7)}


class SlotUnavailable(Exception):
    pass


def find_available_slots(
    esi_level: int, now: datetime | None = None, limit: int = 10
) -> list[dict]:
    if esi_level not in ESI_WINDOWS:
        raise ValueError("only ESI 3-5 are scheduled; ESI 1-2 go to escalation")
    now = now or datetime.now(UTC)
    with get_engine().connect() as conn:
        rows = conn.execute(
            select(Slot)
            .where(~Slot.booked, Slot.start_at > now, Slot.start_at <= now + ESI_WINDOWS[esi_level])
            .order_by(Slot.start_at)
            .limit(limit)
        )  # Core connection: rows, not ORM objects
        return [
            {"slot_id": s.slot_id, "start": s.start_at.isoformat(), "clinician": s.clinician}
            for s in rows
        ]


def book_appointment(slot_id: str, patient_id: str, thread_id: str, idempotency_key: str) -> dict:
    """Idempotent: the same key returns the existing booking instead of booking twice."""
    with get_engine().begin() as conn:
        existing = conn.execute(
            select(Booking).where(Booking.idempotency_key == idempotency_key)
        ).first()
        if existing:
            return {
                "slot_id": existing.slot_id,
                "idempotency_key": idempotency_key,
                "status": "booked",
            }
        taken = conn.execute(
            update(Slot).where(Slot.slot_id == slot_id, ~Slot.booked).values(booked=True)
        ).rowcount
        if not taken:
            raise SlotUnavailable(slot_id)
        conn.execute(
            insert(Booking).values(
                idempotency_key=idempotency_key,
                slot_id=slot_id,
                patient_id=patient_id,
                thread_id=thread_id,
            )
        )
        write_audit(
            conn, thread_id, "system", "booked", {"slot_id": slot_id, "patient_id": patient_id}
        )
    return {"slot_id": slot_id, "idempotency_key": idempotency_key, "status": "booked"}


def send_patient_message(
    patient_id: str, template_id: str, rendered_text: str, thread_id: str, idempotency_key: str
) -> None:
    """Queue a message in the outbox (no real SMS/email in the MVP). Idempotent by key."""
    with get_engine().begin() as conn:
        inserted = conn.execute(
            insert(Outbox)
            .values(
                patient_id=patient_id,
                template_id=template_id,
                rendered_text=rendered_text,
                idempotency_key=idempotency_key,
            )
            .on_conflict_do_nothing(index_elements=["idempotency_key"])
            .returning(Outbox.id)  # rowcount is -1 for ON CONFLICT with psycopg
        ).first()
        if inserted:
            write_audit(conn, thread_id, "system", "message_queued", {"template_id": template_id})
