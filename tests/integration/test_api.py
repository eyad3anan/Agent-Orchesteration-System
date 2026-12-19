"""FastAPI against real Postgres + Redis (docs/API_AND_EVENTS.md). Celery is the one stubbed
boundary: we record what would be enqueued instead of needing a worker."""

import asyncio
import json
import uuid
from types import SimpleNamespace

import httpx
import pytest

from app.api import main
from app.config import get_settings
from app.graph import schemas as s
from app.memory import tasks
from app.workers import events, runner
from tests.fakes import proposal, record, route, use_llm

S = get_settings()
PATIENT = {"X-API-Key": S.PATIENT_API_KEY.get_secret_value()}
CLINICIAN = {"X-API-Key": S.CLINICIAN_API_KEY.get_secret_value()}


@pytest.fixture
def sent(monkeypatch):
    calls = []

    def send_task(name, args):
        calls.append((name, args))
        return SimpleNamespace(id=f"celery-{len(calls)}")

    monkeypatch.setattr(main.celery_app, "send_task", send_task)
    return calls


@pytest.fixture
async def client():
    transport = httpx.ASGITransport(app=main.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


def paused_thread(monkeypatch) -> tuple[str, str]:
    """Run the real runner (fake LLM) until triage asks for ESI approval."""
    use_llm(
        monkeypatch,
        supervisor=[route("intake"), route("triage")],
        intake=[s.IntakeResult(symptom_record=record(), follow_up_question=None)],
        triage=[proposal(esi=4)],
    )
    t = str(uuid.uuid4())
    assert runner.start_run(t, None, "headache 5/10 since yesterday") == "awaiting_approval"
    return t, events.replay(t)[-1]["data"]["approval_id"]


def sse_events(body: str) -> list[dict]:
    return [json.loads(line[6:]) for line in body.splitlines() if line.startswith("data: ")]


# --- auth and error envelope -------------------------------------------------------------


async def test_missing_or_wrong_key_is_401_with_error_envelope(client):
    for headers in ({}, {"X-API-Key": "nope"}):
        r = await client.get(f"/tasks/{uuid.uuid4()}", headers=headers)
        assert r.status_code == 401
        assert r.json()["error"]["code"] == "unauthorized"


async def test_patient_key_cannot_use_clinician_endpoints(client):
    r = await client.get("/approvals/pending", headers=PATIENT)
    assert r.status_code == 403 and r.json()["error"]["code"] == "forbidden"
    r = await client.post(f"/tasks/{uuid.uuid4()}/approve", headers=PATIENT, json={})
    assert r.status_code == 403


async def test_responses_are_not_cacheable(client):
    r = await client.get(f"/tasks/{uuid.uuid4()}", headers=PATIENT)
    assert r.headers["cache-control"] == "no-store"
    assert r.headers["x-content-type-options"] == "nosniff"


# --- POST /tasks ---------------------------------------------------------------------------


async def test_create_task_enqueues_run_graph(client, sent):
    r = await client.post("/tasks", headers=PATIENT, json={"message": "I have a headache"})
    assert r.status_code == 202
    body = r.json()
    t = body["thread_id"]
    assert body["status"] == "queued" and body["stream_url"] == f"/tasks/{t}/stream"
    assert body["task_id"] == "celery-1"
    assert sent == [("app.workers.tasks.run_graph", [t, None, "I have a headache"])]
    assert tasks.get_task(t)["status"] == "queued"


@pytest.mark.parametrize(
    "payload",
    [{"message": ""}, {"message": "x" * 4001}, {}, {"message": "hi", "thread_id": "not-a-uuid"}],
)
async def test_create_task_validation(client, sent, payload):
    r = await client.post("/tasks", headers=PATIENT, json=payload)
    assert r.status_code == 422 and r.json()["error"]["code"] == "validation_error"
    assert sent == []


async def test_create_task_conflict_not_found_and_unknown_patient(client, sent):
    r = await client.post("/tasks", headers=PATIENT, json={"message": "hi"})
    t = r.json()["thread_id"]
    r = await client.post("/tasks", headers=PATIENT, json={"thread_id": t, "message": "again"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "conflict"
    r = await client.post(
        "/tasks", headers=PATIENT, json={"thread_id": str(uuid.uuid4()), "message": "x"}
    )
    assert r.status_code == 404
    r = await client.post(
        "/tasks", headers=PATIENT, json={"patient_id": "pt_nobody", "message": "x"}
    )
    assert r.status_code == 404
    assert len(sent) == 1  # only the first request enqueued anything


async def test_patient_answer_on_awaiting_patient_thread_is_accepted(client, sent):
    r = await client.post("/tasks", headers=PATIENT, json={"message": "hi"})
    t = r.json()["thread_id"]
    tasks.set_status(t, "awaiting_patient")
    r = await client.post(
        "/tasks", headers=PATIENT, json={"thread_id": t, "message": "since monday"}
    )
    assert r.status_code == 202 and sent[-1] == (
        "app.workers.tasks.run_graph",
        [t, None, "since monday"],
    )


# --- GET /tasks/{id} -----------------------------------------------------------------------


async def test_get_task_shows_messages_and_pending_approval(client, monkeypatch, tools):
    t, approval_id = paused_thread(monkeypatch)
    r = await client.get(f"/tasks/{t}", headers=PATIENT)
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "awaiting_approval"
    assert body["pending_approval"] == {"approval_id": approval_id, "action": "assign_esi"}
    assert body["messages"][0] == {"role": "user", "content": "headache 5/10 since yesterday"}


async def test_get_unknown_task_is_404(client):
    r = await client.get(f"/tasks/{uuid.uuid4()}", headers=PATIENT)
    assert r.status_code == 404 and r.json()["error"]["code"] == "not_found"


# --- approvals -----------------------------------------------------------------------------


async def test_approve_enqueues_resume_once(client, sent, monkeypatch, tools):
    t, approval_id = paused_thread(monkeypatch)
    body = {"approval_id": approval_id, "decision": "approved", "reviewer_id": "nurse_1"}
    r = await client.post(f"/tasks/{t}/approve", headers=CLINICIAN, json=body)
    assert r.status_code == 202
    assert r.json() == {"thread_id": t, "approval_id": approval_id, "status": "queued"}
    expected = {
        "decision": "approved",
        "reviewer_id": "nurse_1",
        "edited_payload": None,
        "note": None,
    }
    assert sent == [("app.workers.tasks.resume_graph", [t, approval_id, expected])]

    r = await client.post(f"/tasks/{t}/approve", headers=CLINICIAN, json=body)
    assert r.status_code == 200 and len(sent) == 1  # duplicate: no second resume
    r = await client.post(
        f"/tasks/{t}/approve", headers=CLINICIAN, json=body | {"decision": "rejected", "note": "no"}
    )
    assert r.status_code == 409 and len(sent) == 1


@pytest.mark.parametrize(
    "change",
    [
        {"decision": "rejected"},  # note required
        {"decision": "edited"},  # edited_payload required
        {"decision": "edited", "edited_payload": {"esi_level": 9}},
        {"decision": "edited", "edited_payload": {"slot_id": "s_1"}},  # not editable for ESI
        {"decision": "maybe"},
        {"reviewer_id": ""},
    ],
)
async def test_invalid_decisions_are_422_and_not_claimed(client, sent, monkeypatch, tools, change):
    t, approval_id = paused_thread(monkeypatch)
    body = {"approval_id": approval_id, "decision": "approved", "reviewer_id": "n1"} | change
    r = await client.post(f"/tasks/{t}/approve", headers=CLINICIAN, json=body)
    assert r.status_code == 422 and r.json()["error"]["code"] == "validation_error"
    assert sent == [] and tasks.get_approval(t, approval_id)["decision"] is None


async def test_approve_unknown_approval_is_404(client, sent):
    r = await client.post(
        f"/tasks/{uuid.uuid4()}/approve",
        headers=CLINICIAN,
        json={"approval_id": "ap_x", "decision": "approved", "reviewer_id": "n1"},
    )
    assert r.status_code == 404


async def test_pending_queue_lists_cards(client, monkeypatch, tools):
    t, approval_id = paused_thread(monkeypatch)
    r = await client.get("/approvals/pending?action=assign_esi&limit=500", headers=CLINICIAN)
    assert r.status_code == 200
    card = next(c for c in r.json() if c["approval_id"] == approval_id)
    assert card["proposal"]["esi_level"] == 4 and card["editable_fields"] == [
        "esi_level",
        "rationale",
    ]
    assert (await client.get("/approvals/pending?limit=0", headers=CLINICIAN)).status_code == 422


# --- SSE stream ----------------------------------------------------------------------------


async def test_stream_of_idle_thread_replays_and_closes(client, monkeypatch, tools):
    t, _ = paused_thread(monkeypatch)
    r = await client.get(f"/tasks/{t}/stream", headers=CLINICIAN)
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
    got = sse_events(r.text)
    assert [e["seq"] for e in got] == [e["seq"] for e in events.replay(t)]
    assert got[-1]["type"] == "approval_required"
    assert f"id: {got[-1]['seq']}" in r.text


async def test_stream_resumes_after_last_event_id(client, monkeypatch, tools):
    t, _ = paused_thread(monkeypatch)
    r = await client.get(f"/tasks/{t}/stream", headers={**CLINICIAN, "Last-Event-ID": "3"})
    assert [e["seq"] for e in sse_events(r.text)][0] == 4


async def test_patient_stream_hides_approval_details(client, monkeypatch, tools):
    t, _ = paused_thread(monkeypatch)
    r = await client.get(f"/tasks/{t}/stream", headers=PATIENT)
    last = sse_events(r.text)[-1]
    assert last["type"] == "waiting_for_clinician" and last["data"] == {}
    assert "esi_level" not in r.text


async def test_stream_follows_a_running_thread_until_terminal_event(client):
    t = str(uuid.uuid4())
    tasks.ensure_task(t, None, status="running")
    events.publish(t, "run_started")

    async def worker():
        await asyncio.sleep(0.5)
        events.publish(t, "node_update", {"fields": []}, node="intake")
        tasks.set_status(t, "completed")
        events.publish(t, "done", {"status": "completed"})

    job = asyncio.create_task(worker())
    r = await asyncio.wait_for(client.get(f"/tasks/{t}/stream", headers=CLINICIAN), timeout=10)
    await job
    assert [e["type"] for e in sse_events(r.text)] == ["run_started", "node_update", "done"]


async def test_stream_of_unknown_thread_is_404(client):
    assert (await client.get(f"/tasks/{uuid.uuid4()}/stream", headers=PATIENT)).status_code == 404


# --- health --------------------------------------------------------------------------------


async def test_health_ok_and_degraded(client, monkeypatch):
    monkeypatch.setattr(main, "count_workers", lambda: 1)
    events.redis_client().delete("graph")
    events.redis_client().rpush("graph", "a", "b")  # two tasks waiting on the Celery queue
    r = await client.get("/health")
    events.redis_client().delete("graph")
    assert r.status_code == 200
    assert r.json() == {
        "status": "ok",
        "postgres": "ok",
        "redis": "ok",
        "chroma": "ok",
        "workers": 1,
        "queue_depth": 2,
    }
    monkeypatch.setattr(main, "count_workers", lambda: 0)
    r = await client.get("/health")
    assert r.status_code == 503 and r.json()["status"] == "degraded"


def test_openapi_documents_every_status_the_contract_promises():
    paths = main.app.openapi()["paths"]
    expected = {
        ("post", "/tasks"): {"202", "401", "404", "409", "422", "503"},
        ("get", "/tasks/{thread_id}"): {"200", "401", "404", "422"},
        ("get", "/tasks/{thread_id}/stream"): {"200", "401", "404", "422"},
        ("post", "/tasks/{thread_id}/approve"): {
            "200",
            "202",
            "401",
            "403",
            "404",
            "409",
            "422",
            "503",
        },
        ("get", "/approvals/pending"): {"200", "401", "403", "422"},
        ("get", "/health"): {"200", "503"},
        ("get", "/tasks/{thread_id}/history"): {"200", "401", "403", "404", "422"},
    }
    assert {(m, p): set(paths[p][m]["responses"]) for m, p in expected} == expected
    assert "ErrorBody" in main.app.openapi()["components"]["schemas"]


# --- history -------------------------------------------------------------------------------


async def test_history_is_a_timeline_of_changes(client, monkeypatch, tools):
    t, _ = paused_thread(monkeypatch)
    r = await client.get(f"/tasks/{t}/history", headers=CLINICIAN)
    assert r.status_code == 200
    steps = r.json()
    assert [s["step"] for s in steps] == sorted(s["step"] for s in steps)  # oldest first
    assert {"checkpoint_id", "step", "next_node", "ts", "state_diff"} <= set(steps[0])
    nodes = [s["next_node"] for s in steps]
    assert nodes.index("intake") < nodes.index("triage") < nodes.index("human_review")
    first_user = next(s for s in steps if "messages" in s["state_diff"])["state_diff"]["messages"]
    assert first_user == [{"role": "user", "content": "headache 5/10 since yesterday"}]
    triage_done = next(s for s in steps if "triage" in s["state_diff"])
    assert triage_done["state_diff"]["triage"]["esi_level"] == 4
    assert not any(k.startswith("branch:") for s in steps for k in s["state_diff"])


async def test_history_is_clinician_only_and_404s(client):
    assert (await client.get(f"/tasks/{uuid.uuid4()}/history", headers=PATIENT)).status_code == 403
    assert (
        await client.get(f"/tasks/{uuid.uuid4()}/history", headers=CLINICIAN)
    ).status_code == 404
