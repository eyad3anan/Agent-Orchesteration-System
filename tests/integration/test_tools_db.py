"""Scheduling/messaging tools against real Postgres. Needs docker + `alembic upgrade head`."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
import sqlalchemy as sa

from app.memory.models import get_engine
from app.tools import scheduling as sched


@pytest.fixture
def slots():
    now = datetime.now(UTC)
    tag = uuid.uuid4().hex[:6]
    rows = [
        (f"t_{tag}_soon", now + timedelta(hours=5)),
        (f"t_{tag}_2d", now + timedelta(days=2)),
        (f"t_{tag}_6d", now + timedelta(days=6)),
        (f"t_{tag}_past", now - timedelta(hours=1)),
    ]
    with get_engine().begin() as conn:
        for sid, start in rows:
            conn.execute(
                sa.text("INSERT INTO slots (slot_id, start_at, clinician) VALUES (:s, :t, 'Test')"),
                {"s": sid, "t": start},
            )
    yield {name.split("_")[-1]: sid for sid, _ in rows for name in [sid]}
    with get_engine().begin() as conn:
        conn.execute(sa.text("DELETE FROM bookings WHERE slot_id LIKE :p"), {"p": f"t_{tag}%"})
        conn.execute(sa.text("DELETE FROM slots WHERE slot_id LIKE :p"), {"p": f"t_{tag}%"})


def ids(esi):
    return {s["slot_id"] for s in sched.find_available_slots(esi, limit=500)}


def test_windows_by_esi(slots):
    assert slots["soon"] in ids(3) and slots["2d"] not in ids(3)
    assert slots["2d"] in ids(4) and slots["6d"] not in ids(4)
    assert slots["6d"] in ids(5)
    assert slots["past"] not in ids(5)
    with pytest.raises(ValueError):
        sched.find_available_slots(2)


def test_booking_is_idempotent_and_exclusive(slots):
    tid = str(uuid.uuid4())
    key = f"{tid}:ap_1"
    sched.book_appointment(slots["soon"], "pt_test", tid, key)
    sched.book_appointment(slots["soon"], "pt_test", tid, key)  # retry: no error, no second booking
    assert slots["soon"] not in ids(3)
    with get_engine().connect() as conn:
        n = conn.execute(
            sa.text("SELECT count(*) FROM bookings WHERE idempotency_key=:k"), {"k": key}
        ).scalar()
        audit = conn.execute(
            sa.text("SELECT count(*) FROM audit_log WHERE thread_id=:t AND event='booked'"),
            {"t": tid},
        ).scalar()
    assert n == 1 and audit == 1
    with pytest.raises(sched.SlotUnavailable):
        sched.book_appointment(slots["soon"], "pt_other", str(uuid.uuid4()), "other-key")


def test_outbox_is_idempotent():
    tid = str(uuid.uuid4())
    for _ in range(2):
        sched.send_patient_message("pt_test", "knowledge_answer", "hello", tid, f"{tid}:ap_9")
    with get_engine().connect() as conn:
        n = conn.execute(
            sa.text("SELECT count(*) FROM outbox WHERE idempotency_key=:k"), {"k": f"{tid}:ap_9"}
        ).scalar()
        audits = conn.execute(
            sa.text("SELECT count(*) FROM audit_log WHERE thread_id=:t AND event='message_queued'"),
            {"t": tid},
        ).scalar()
    assert n == 1 and audits == 1
