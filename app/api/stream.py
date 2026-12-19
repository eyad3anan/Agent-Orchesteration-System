"""SSE source for one thread: replay from the Redis buffer, then follow Pub/Sub live.

The stream covers one run: it closes after a terminal event (approval_required, done, error),
or right away if the thread is idle. Clients reconnect with Last-Event-ID after they act
(send a message, approve), which is when the next run starts.
"""

import asyncio
import json
from collections.abc import AsyncIterator

import redis.asyncio as aredis

from app.config import get_settings
from app.memory import tasks
from app.workers import events

TERMINAL = {"approval_required", "done", "error"}
ACTIVE = {"queued", "running"}


async def thread_events(thread_id: str, after: int = 0) -> AsyncIterator[dict]:
    r = aredis.from_url(get_settings().REDIS_URL, decode_responses=True)
    pubsub = r.pubsub()
    await pubsub.subscribe(events.channel(thread_id))  # subscribe before replay: no gap
    try:
        log = await asyncio.to_thread(events.replay, thread_id)
        task = await asyncio.to_thread(tasks.get_task, thread_id)  # read after the log, see below
        for e in log:
            if e["seq"] > after:
                yield e
                after = e["seq"]
        # The worker sets the final status before publishing the terminal event, so "idle and the
        # log ends in a terminal event" means the run is fully published.
        if task["status"] not in ACTIVE and (not log or log[-1]["type"] in TERMINAL):
            return
        async for msg in pubsub.listen():
            if msg["type"] != "message":
                continue
            e = json.loads(msg["data"])
            if e["seq"] <= after:  # already sent from the replay
                continue
            yield e
            after = e["seq"]
            if e["type"] in TERMINAL:
                return
    finally:
        await pubsub.aclose()
        await r.aclose()


def patient_view(event: dict) -> dict:
    """Patients see that a clinician is reviewing, not the proposal itself."""
    if event["type"] == "approval_required":
        return event | {"type": "waiting_for_clinician", "data": {}}
    return event
