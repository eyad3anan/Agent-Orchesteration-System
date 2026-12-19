"""Runner against real Postgres (checkpoints, tasks, approvals) and Redis (events); fake LLM."""

import uuid

import pytest
import sqlalchemy as sa
from langgraph.errors import GraphRecursionError

from app.graph import schemas as s
from app.memory import tasks
from app.memory.models import get_engine
from app.workers import events, runner
from tests.fakes import proposal, record, route, use_llm


def types(thread_id, after=0):
    return [e["type"] for e in events.replay(thread_id, after)]


def approval_rows(thread_id):
    with get_engine().connect() as conn:
        return conn.execute(
            sa.text(
                "SELECT approval_id, action FROM approvals WHERE thread_id=:t ORDER BY created_at"
            ),
            {"t": thread_id},
        ).all()


def test_run_pauses_for_approval_with_rows_and_events(monkeypatch, tools):
    use_llm(
        monkeypatch,
        supervisor=[route("intake"), route("triage")],
        intake=[s.IntakeResult(symptom_record=record(), follow_up_question=None)],
        triage=[proposal(esi=4)],
    )
    t = str(uuid.uuid4())
    assert (
        runner.start_run(t, None, "headache 5/10 since yesterday", celery_task_id="c-1")
        == "awaiting_approval"
    )

    seen = types(t)
    assert seen[0] == "run_started" and seen[-1] == "approval_required"
    assert "routing" in seen and "node_update" in seen
    row = tasks.get_task(t)
    assert row["status"] == "awaiting_approval" and row["celery_task_id"] == "c-1"
    assert [a for _, a in approval_rows(t)] == ["assign_esi"]
    last = events.replay(t)[-1]
    assert last["data"]["proposal"]["esi_level"] == 4


def test_resume_continues_and_duplicate_resume_is_noop(monkeypatch, tools):
    use_llm(
        monkeypatch,
        supervisor=[route("intake"), route("triage"), route("scheduling"), route("FINISH")],
        intake=[s.IntakeResult(symptom_record=record(), follow_up_question=None)],
        triage=[proposal(esi=4)],
        scheduling=[s.SlotChoice(slot_id="s_1", reason="earliest")],
    )
    t = str(uuid.uuid4())
    runner.start_run(t, None, "headache")
    ((esi_approval, _),) = approval_rows(t)
    decision = {"decision": "approved", "reviewer_id": "nurse_1"}

    assert runner.resume_run(t, esi_approval, decision) == "awaiting_approval"  # now booking
    after_first = len(events.replay(t))
    assert runner.resume_run(t, esi_approval, decision) == "noop"  # same approval twice
    assert len(events.replay(t)) == after_first  # nothing published, nothing re-run

    booking_approval = approval_rows(t)[-1][0]
    assert runner.resume_run(t, booking_approval, decision) == "completed"
    assert types(t)[-1] == "done" and events.replay(t)[-1]["data"] == {"status": "completed"}
    assert "approval_resolved" in types(t)
    assert tasks.get_task(t)["status"] == "completed"
    assert len(tools["book"]) == 1


def test_resume_with_unknown_approval_is_noop(monkeypatch, tools):
    t = str(uuid.uuid4())
    assert runner.resume_run(t, "ap_nope", {"decision": "approved", "reviewer_id": "n"}) == "noop"


def test_intake_question_ends_run_awaiting_patient(monkeypatch, tools):
    use_llm(
        monkeypatch,
        supervisor=[route("intake")],
        intake=[
            s.IntakeResult(
                symptom_record=record(complete=False, severity_0_10=None),
                follow_up_question="How bad?",
            )
        ],
    )
    t = str(uuid.uuid4())
    assert runner.start_run(t, None, "headache") == "awaiting_patient"
    log = events.replay(t)
    assert [e["data"] for e in log if e["type"] == "assistant_message"] == [{"content": "How bad?"}]
    assert log[-1]["type"] == "done" and log[-1]["data"] == {"status": "awaiting_patient"}
    assert tasks.get_task(t)["status"] == "awaiting_patient"


def test_emergency_publishes_escalated_before_approval(monkeypatch, tools):
    use_llm(monkeypatch, escalation=["- chest pain"])
    t = str(uuid.uuid4())
    assert runner.start_run(t, None, "crushing chest pain down my left arm") == "awaiting_approval"
    seen = types(t)
    assert seen.index("escalated") < seen.index("approval_required")
    ((approval_id, action),) = approval_rows(t)
    assert action == "emergency_escalation"
    assert (
        runner.resume_run(t, approval_id, {"decision": "approved", "reviewer_id": "dr"})
        == "escalated"
    )
    assert tasks.get_task(t)["status"] == "escalated"


def test_unexpected_error_marks_failed_and_reraises(monkeypatch, tools):
    use_llm(monkeypatch, supervisor=[RuntimeError("boom")])
    t = str(uuid.uuid4())
    with pytest.raises(RuntimeError):
        runner.start_run(t, None, "headache")
    last = events.replay(t)[-1]
    assert last["type"] == "error" and last["data"]["code"] == "internal"
    assert tasks.get_task(t)["status"] == "failed"


def test_recursion_limit_marks_failed_without_raising(monkeypatch, tools):
    def explode(*a, **kw):
        raise GraphRecursionError("limit")

    monkeypatch.setattr(runner.graph(), "stream", explode)
    t = str(uuid.uuid4())
    assert runner.start_run(t, None, "headache") == "failed"
    last = events.replay(t)[-1]
    assert last["type"] == "error" and last["data"]["code"] == "recursion_limit"


class WorkerKilled(BaseException):
    """Stands in for the worker process dying mid-run: not an Exception, so nothing marks it failed."""


def test_redelivered_run_after_crash_resumes_without_duplicating_message(monkeypatch, tools):
    from app.graph.builder import run_config

    use_llm(
        monkeypatch,
        supervisor=[route("intake"), route("triage")],
        intake=[s.IntakeResult(symptom_record=record(), follow_up_question=None)],
        triage=[WorkerKilled(), proposal(esi=4)],
    )
    t = str(uuid.uuid4())
    with pytest.raises(WorkerKilled):
        runner.start_run(t, None, "headache 5/10 since yesterday", celery_task_id="c-crash")
    assert tasks.get_task(t)["status"] == "running"  # what a crash leaves behind

    # Celery (acks_late) redelivers the same task id to a fresh worker
    assert (
        runner.start_run(t, None, "headache 5/10 since yesterday", celery_task_id="c-crash")
        == "awaiting_approval"
    )
    said = [
        m for m in runner.graph().get_state(run_config(t)).values["messages"] if m.type == "human"
    ]
    assert len(said) == 1
    assert [a for _, a in approval_rows(t)] == ["assign_esi"]
    # a late duplicate delivery after the run finished does nothing
    assert (
        runner.start_run(t, None, "headache 5/10 since yesterday", celery_task_id="c-crash")
        == "noop"
    )


def test_redelivery_after_graph_finished_but_before_status_saved(monkeypatch, tools):
    """Crash window: the graph ran to its end (intake asked a question), status not saved yet."""
    from app.graph.builder import run_config

    use_llm(
        monkeypatch,
        supervisor=[route("intake")],
        intake=[
            s.IntakeResult(
                symptom_record=record(complete=False, severity_0_10=None),
                follow_up_question="How bad?",
            )
        ],
    )
    real_finish = runner._finish
    monkeypatch.setattr(runner, "_finish", lambda tid: (_ for _ in ()).throw(WorkerKilled()))
    t = str(uuid.uuid4())
    with pytest.raises(WorkerKilled):
        runner.start_run(t, None, "headache", celery_task_id="c-late")
    monkeypatch.setattr(runner, "_finish", real_finish)

    assert runner.start_run(t, None, "headache", celery_task_id="c-late") == "awaiting_patient"
    msgs = runner.graph().get_state(run_config(t)).values["messages"]
    assert [m.type for m in msgs] == ["human", "ai"]  # no second "headache", no second question
