import hashlib
import json

from sqlalchemy import Connection, insert

from app.memory.models import AuditLog


def write_audit(conn: Connection, thread_id: str, actor: str, event: str, payload: dict) -> None:
    """Append-only audit row, written in the caller's transaction (docs/MEMORY_SCHEMA.md §2)."""
    canonical = json.dumps(payload, sort_keys=True, default=str)
    conn.execute(
        insert(AuditLog).values(
            thread_id=thread_id,
            actor=actor,
            event=event,
            payload_hash=hashlib.sha256(canonical.encode()).hexdigest(),
            payload=json.loads(canonical),
        )
    )
