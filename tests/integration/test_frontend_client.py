"""frontend/api_client.py against the real FastAPI app (in-process), real Postgres and Redis."""

import uuid
from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient

from app.api import main
from app.config import get_settings
from frontend.api_client import ApiError, CareFlowClient
from tests.integration.test_api import paused_thread

S = get_settings()


@pytest.fixture
def http(monkeypatch):
    monkeypatch.setattr(main.celery_app, "send_task", lambda name, args: SimpleNamespace(id="c-1"))
    with TestClient(main.app) as c:
        yield c


def test_patient_flow_send_then_read_events(http):
    patient = CareFlowClient(http, S.PATIENT_API_KEY.get_secret_value())
    accepted = patient.send_message("I have a headache")
    t = accepted["thread_id"]
    assert accepted["status"] == "queued" and patient.task(t)["status"] == "queued"

    from app.memory import tasks
    from app.workers import events

    events.publish(t, "assistant_message", {"content": "How bad is it?"})
    tasks.set_status(t, "awaiting_patient")
    events.publish(t, "done", {"status": "awaiting_patient"})
    got = list(patient.events(t))
    assert [e["type"] for e in got] == ["assistant_message", "done"]
    assert list(patient.events(t, after=got[-1]["seq"])) == []  # idle, nothing new


def test_clinician_flow_pending_history_approve(http, monkeypatch, tools):
    t, approval_id = paused_thread(monkeypatch)
    clinician = CareFlowClient(http, S.CLINICIAN_API_KEY.get_secret_value())
    card = next(c for c in clinician.pending(limit=500) if c["approval_id"] == approval_id)
    assert card["action"] == "assign_esi"
    assert clinician.history(t)[-1]["next_node"] == "human_review"
    out = clinician.approve(t, approval_id, "edited", "nurse_1", edited_payload={"esi_level": 3})
    assert out["status"] == "queued"


def test_errors_carry_code_and_message(http):
    patient = CareFlowClient(http, S.PATIENT_API_KEY.get_secret_value())
    with pytest.raises(ApiError) as e:
        patient.task(str(uuid.uuid4()))
    assert e.value.status == 404 and e.value.code == "not_found"
    with pytest.raises(ApiError) as e:
        patient.pending()
    assert e.value.code == "forbidden"


def test_unreachable_api_is_a_clear_error():
    import httpx

    client = CareFlowClient(httpx.Client(base_url="http://127.0.0.1:9"), "k")
    with pytest.raises(ApiError) as e:
        client.task(str(uuid.uuid4()))
    assert e.value.code == "unreachable"
