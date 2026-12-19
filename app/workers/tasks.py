"""Celery tasks: thin wrappers so all logic stays testable in app/workers/runner.py."""

from app.workers import runner
from app.workers.celery_app import celery_app


@celery_app.task(bind=True, name="app.workers.tasks.run_graph")
def run_graph(self, thread_id: str, patient_id: str | None, message: str) -> str:
    return runner.start_run(thread_id, patient_id, message, celery_task_id=self.request.id)


@celery_app.task(bind=True, name="app.workers.tasks.resume_graph")
def resume_graph(self, thread_id: str, approval_id: str, decision: dict) -> str:
    return runner.resume_run(thread_id, approval_id, decision, celery_task_id=self.request.id)
