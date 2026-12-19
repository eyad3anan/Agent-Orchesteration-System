"""Real Celery worker process + real Redis broker + real Postgres + real LLM (at most 1 call).
Run: uv run pytest tests/evals/test_worker_live.py -m evals"""

import json
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest

from app.memory import tasks as task_rows
from app.workers import events
from app.workers.tasks import resume_graph, run_graph

pytestmark = pytest.mark.evals
ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def worker(tmp_path_factory):
    log = tmp_path_factory.mktemp("worker") / "worker.log"
    cmd = [
        sys.executable,
        "-m",
        "celery",
        "-A",
        "app.workers.celery_app",
        "worker",
        "-Q",
        "graph",
        "--pool=solo",
        "-l",
        "info",
        "--without-heartbeat",
        "--without-gossip",
    ]
    with open(log, "w") as out:
        proc = subprocess.Popen(cmd, cwd=ROOT, stdout=out, stderr=subprocess.STDOUT)
    try:
        deadline = time.time() + 60
        while "ready" not in log.read_text(errors="ignore"):
            assert proc.poll() is None, log.read_text(errors="ignore")
            assert time.time() < deadline, "worker did not start:\n" + log.read_text(
                errors="ignore"
            )
            time.sleep(0.5)
        yield log
    finally:
        proc.terminate()
        proc.wait(timeout=30)


def collect(pubsub, until_type, timeout=120):
    seen, deadline = [], time.time() + timeout
    while time.time() < deadline:
        msg = pubsub.get_message(timeout=1)
        if msg:
            seen.append(json.loads(msg["data"]))
            if seen[-1]["type"] in (until_type, "error"):
                return seen
    raise AssertionError(f"no {until_type} event; got {[e['type'] for e in seen]}")


def test_emergency_case_through_real_worker(worker):
    t = str(uuid.uuid4())
    pubsub = events.redis_client().pubsub(ignore_subscribe_messages=True)
    pubsub.subscribe(events.channel(t))  # subscribe first, like the API's SSE endpoint

    result = run_graph.delay(t, None, "crushing chest pain spreading to my left arm, sweating")
    live = collect(pubsub, "approval_required")
    assert result.get(timeout=120) == "awaiting_approval"
    types = [e["type"] for e in live]
    assert types[0] == "run_started" and "escalated" in types
    seqs = [e["seq"] for e in live]
    assert seqs == sorted(seqs) and len(set(seqs)) == len(seqs)
    pending = live[-1]["data"]
    assert pending["action"] == "emergency_escalation" and pending["priority"] == "critical"
    assert any(
        "emergency" in e["data"].get("content", "").lower()
        for e in live
        if e["type"] == "assistant_message"
    )

    resume_graph.delay(t, pending["approval_id"], {"decision": "approved", "reviewer_id": "dr_1"})
    done = collect(pubsub, "done")
    pubsub.close()
    assert done[-1]["data"] == {"status": "escalated"}
    assert task_rows.get_task(t)["status"] == "escalated"
    assert [e["seq"] for e in events.replay(t)] == list(range(1, len(events.replay(t)) + 1))
