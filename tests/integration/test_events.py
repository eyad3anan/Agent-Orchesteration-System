"""Event envelope + Redis Pub/Sub + replay buffer (docs/API_AND_EVENTS.md). Needs docker."""

import json
import time
import uuid

from app.workers import events


def tid() -> str:
    return str(uuid.uuid4())


def test_envelope_shape_and_per_thread_sequence():
    a, b = tid(), tid()
    first = events.publish(a, "run_started", {"task_id": "x"})
    second = events.publish(a, "routing", {"next_agent": "intake"}, node="supervisor")
    other = events.publish(b, "run_started")
    assert set(first) == {"v", "thread_id", "seq", "ts", "type", "node", "data"}
    assert (first["seq"], second["seq"], other["seq"]) == (1, 2, 1)
    assert first["v"] == 1 and first["thread_id"] == a and first["node"] is None
    assert second["node"] == "supervisor" and second["data"] == {"next_agent": "intake"}


def test_replay_returns_only_events_after_seq():
    t = tid()
    for i in range(5):
        events.publish(t, "node_update", {"i": i})
    assert [e["data"]["i"] for e in events.replay(t, after_seq=3)] == [3, 4]
    assert len(events.replay(t)) == 5


def test_replay_buffer_is_capped():
    t = tid()
    for i in range(events.LOG_MAXLEN + 20):
        events.publish(t, "node_update", {"i": i})
    log = events.replay(t)
    assert len(log) == events.LOG_MAXLEN
    assert log[-1]["seq"] == events.LOG_MAXLEN + 20  # newest kept, oldest trimmed


def test_subscriber_receives_published_events():
    t = tid()
    pubsub = events.redis_client().pubsub(ignore_subscribe_messages=True)
    pubsub.subscribe(events.channel(t))
    events.publish(t, "done", {"status": "completed"})
    deadline, msg = time.time() + 3, None
    while time.time() < deadline and msg is None:
        msg = pubsub.get_message(timeout=0.2)
    pubsub.close()
    assert msg is not None and json.loads(msg["data"])["type"] == "done"


def test_sequence_survives_replay_buffer_expiry():
    """A thread can wait days for approval; seq must keep increasing or reconnecting
    clients (Last-Event-ID) would drop the new events as already seen."""
    t = tid()
    events.publish(t, "approval_required")
    r = events.redis_client()
    r.delete(f"events_log:{t}")  # buffer expired while waiting
    assert r.ttl(f"seq:{t}") == -1  # counter itself never expires
    assert events.publish(t, "approval_resolved")["seq"] == 2
