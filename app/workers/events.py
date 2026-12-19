"""Run events: Redis Pub/Sub for live listeners + a capped Redis Stream so SSE clients can
reconnect with Last-Event-ID without missing anything (docs/API_AND_EVENTS.md)."""

import json
from datetime import UTC, datetime
from functools import lru_cache

import redis

from app.config import get_settings

LOG_MAXLEN = 500
TTL_SECONDS = 24 * 3600  # refreshed on every event; a quiet thread's buffer expires after a day
# seq:{thread_id} never expires: a thread can wait days for approval and seq must keep growing.
# The thread purge job (Phase 9) deletes it with the thread.


def channel(thread_id: str) -> str:
    return f"events:{thread_id}"


def _log_key(thread_id: str) -> str:
    return f"events_log:{thread_id}"


def _seq_key(thread_id: str) -> str:
    return f"seq:{thread_id}"


@lru_cache
def redis_client() -> redis.Redis:
    return redis.from_url(get_settings().REDIS_URL, decode_responses=True)


def publish(thread_id: str, type_: str, data: dict | None = None, node: str | None = None) -> dict:
    r = redis_client()
    seq = r.incr(_seq_key(thread_id))
    event = {
        "v": 1,
        "thread_id": thread_id,
        "seq": seq,
        "ts": datetime.now(UTC).isoformat(),
        "type": type_,
        "node": node,
        "data": data or {},
    }
    payload = json.dumps(event, default=str)
    pipe = r.pipeline()
    pipe.xadd(_log_key(thread_id), {"event": payload}, maxlen=LOG_MAXLEN, approximate=False)
    pipe.publish(channel(thread_id), payload)
    pipe.expire(_log_key(thread_id), TTL_SECONDS)
    pipe.execute()
    return event


def replay(thread_id: str, after_seq: int = 0) -> list[dict]:
    """Buffered events with seq > after_seq, oldest first."""
    entries = redis_client().xrange(_log_key(thread_id))
    events = [json.loads(fields["event"]) for _, fields in entries]
    return [e for e in events if e["seq"] > after_seq]
