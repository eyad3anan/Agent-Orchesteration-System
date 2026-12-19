"""Celery app. Start a worker:

uv run celery -A app.workers.celery_app worker -l info -Q graph --pool=solo   # Windows dev
uv run celery -A app.workers.celery_app worker -l info -Q graph -c 2          # Linux/Docker
"""

from celery import Celery

from app.config import get_settings

_url = get_settings().REDIS_URL

celery_app = Celery("careflow", broker=_url, backend=_url, include=["app.workers.tasks"])
celery_app.conf.update(
    # a task is acked only after it finishes, and re-queued if the worker dies mid-run;
    # resume_run / book_appointment / outbox are idempotent, so a redelivery is safe
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,  # graph runs are long; don't hoard tasks
    task_soft_time_limit=240,
    task_time_limit=300,
    broker_transport_options={"visibility_timeout": 3600},  # must exceed task_time_limit
    result_expires=24 * 3600,
    task_routes={"app.workers.tasks.*": {"queue": "graph"}},
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
)
