"""Mock clinic calendar: hourly slots 09:00-16:00 UTC for the next 7 days, 3 demo clinicians.
Run: `uv run python -m app.memory.seed_slots` (idempotent)."""

from datetime import UTC, datetime, timedelta

from sqlalchemy.dialects.postgresql import insert

from app.memory.models import Slot, get_engine

CLINICIANS = ["Clinician A (demo)", "Clinician B (demo)", "Clinician C (demo)"]


def main(days: int = 7) -> int:
    today = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    rows = [
        {
            "slot_id": f"s_{(today + timedelta(days=d, hours=h)):%Y%m%d%H}_{i}",
            "start_at": today + timedelta(days=d, hours=h),
            "clinician": c,
        }
        for d in range(days + 1)
        for h in range(9, 17)
        for i, c in enumerate(CLINICIANS)
    ]
    with get_engine().begin() as conn:
        conn.execute(insert(Slot).values(rows).on_conflict_do_nothing(index_elements=["slot_id"]))
    return len(rows)


if __name__ == "__main__":
    print(f"{main()} slots ensured")
