"""Celery tasks in eager mode (same process, fake LLM) + the reliability settings DEPLOYMENT.md requires."""

import uuid

import pytest

from app.graph import schemas as s
from app.memory import tasks as task_rows
from app.workers import events
from app.workers.celery_app import celery_app
from app.workers.tasks import resume_graph, run_graph
from tests.fakes import proposal, record, route, use_llm


@pytest.fixture
def eager():
    celery_app.conf.task_always_eager = True
    celery_app.conf.task_eager_propagates = True
    yield
    celery_app.conf.task_always_eager = False


def test_reliability_settings():
    c = celery_app.conf
    assert c.task_acks_late and c.task_reject_on_worker_lost
    assert c.worker_prefetch_multiplier == 1
    assert (
        c.task_soft_time_limit
        < c.task_time_limit
        < c.broker_transport_options["visibility_timeout"]
    )
    assert c.task_routes["app.workers.tasks.*"] == {"queue": "graph"}


def test_run_then_resume_through_celery(eager, monkeypatch, tools):
    use_llm(
        monkeypatch,
        supervisor=[route("intake"), route("triage"), route("FINISH")],
        intake=[s.IntakeResult(symptom_record=record(), follow_up_question=None)],
        triage=[proposal(esi=5)],
    )
    t = str(uuid.uuid4())
    result = run_graph.delay(t, None, "mild headache 2/10 for a day")
    assert result.get() == "awaiting_approval"
    assert task_rows.get_task(t)["celery_task_id"] == result.id

    approval_id = events.replay(t)[-1]["data"]["approval_id"]
    out = resume_graph.delay(t, approval_id, {"decision": "approved", "reviewer_id": "n1"})
    assert out.get() == "completed"
    assert events.replay(t)[-1]["type"] == "done"


def test_beat_schedules_the_upkeep_tasks():
    import app.workers.tasks  # noqa: F401  registers the tasks

    sched = {e["task"]: e["schedule"] for e in celery_app.conf.beat_schedule.values()}
    assert sched["app.workers.tasks.sweep_orphans"] == 300
    assert sched["app.workers.tasks.purge_patient_memory"] == 24 * 3600
    assert set(sched) <= set(celery_app.tasks)


def test_sweep_task_enqueues_through_celery(monkeypatch):
    from app.workers import maintenance, tasks

    sent = []
    monkeypatch.setattr(celery_app, "send_task", lambda name, args: sent.append((name, args)))
    monkeypatch.setattr(
        maintenance, "sweep_orphans", lambda enqueue: enqueue("x", [1]) or {"ok": []}
    )
    assert tasks.sweep_orphans() == {"ok": []}
    assert sent == [("x", [1])]
