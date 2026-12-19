"""FastAPI app (docs/API_AND_EVENTS.md). It only enqueues Celery tasks, reads state and streams
events: the graph never runs here (CLAUDE.md rule 5), so this module must not import app.graph.builder
or app.workers.tasks.

Routes that only make blocking DB calls are plain `def`: FastAPI runs them in its thread pool.
"""

import asyncio
import json
import uuid
from hmac import compare_digest
from typing import Annotated, Literal

import structlog
from fastapi import Depends, FastAPI, Header, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from langchain_core.messages import AIMessage, HumanMessage
from sqlalchemy import text
from sse_starlette import EventSourceResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api.schemas import (
    ApprovalAccepted,
    ApprovalIn,
    ErrorBody,
    Health,
    Message,
    PendingRef,
    TaskAccepted,
    TaskCreate,
    TaskView,
)
from app.api.stream import patient_view, thread_events
from app.config import get_settings
from app.graph.nodes.human_review import validate_decision
from app.memory import tasks
from app.memory.checkpointer import get_checkpointer
from app.memory.models import get_engine
from app.memory.vector_store import get_client
from app.workers import events
from app.workers.celery_app import celery_app

RUN_GRAPH = "app.workers.tasks.run_graph"
RESUME_GRAPH = "app.workers.tasks.resume_graph"
Role = Literal["patient", "clinician"]


def errors(*codes: int) -> dict:
    """OpenAPI entries for the error envelope (422 replaces FastAPI's default shape)."""
    return {c: {"model": ErrorBody} for c in (401, 422, *codes)}


log = structlog.get_logger()
app = FastAPI(title="CareFlow API", version="1.0.0")


# --- errors: one envelope everywhere ------------------------------------------------------


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str):
        self.status, self.code, self.message = status, code, message


def _error(status: int, code: str, message: str, **extra) -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message, **extra}}, status_code=status)


@app.exception_handler(ApiError)
async def _api_error(_: Request, e: ApiError) -> JSONResponse:
    return _error(e.status, e.code, e.message)


@app.exception_handler(RequestValidationError)
async def _validation_error(_: Request, e: RequestValidationError) -> JSONResponse:
    # loc + msg only: pydantic's `input` would echo the patient's message back (PHI)
    details = [{"loc": list(err["loc"]), "msg": err["msg"]} for err in e.errors()]
    return _error(422, "validation_error", "invalid request", details=details)


@app.exception_handler(StarletteHTTPException)
async def _http_error(_: Request, e: StarletteHTTPException) -> JSONResponse:
    return _error(
        e.status_code, "not_found" if e.status_code == 404 else "http_error", str(e.detail)
    )


@app.exception_handler(Exception)
async def _internal(_: Request, e: Exception) -> JSONResponse:
    log.error("unhandled_error", error=type(e).__name__)  # no message: it may contain PHI
    return _error(500, "internal", "internal error")


@app.middleware("http")
async def _security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"  # responses carry patient data
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


# --- auth ---------------------------------------------------------------------------------


def role_of(x_api_key: str | None = Header(None)) -> Role:
    # shortcut: one shared key per role, not per patient; any patient-key holder who knows a
    # thread_id (an unguessable UUIDv4) can read it. Upgrade to per-patient tokens before real use.
    s = get_settings()
    key = (x_api_key or "").encode()
    if key and compare_digest(key, s.CLINICIAN_API_KEY.get_secret_value().encode()):
        return "clinician"
    if key and compare_digest(key, s.PATIENT_API_KEY.get_secret_value().encode()):
        return "patient"
    raise ApiError(401, "unauthorized", "missing or invalid X-API-Key")


def clinician_only(role: Annotated[Role, Depends(role_of)]) -> Role:
    if role != "clinician":
        raise ApiError(403, "forbidden", "clinician key required")
    return role


AnyKey = Annotated[Role, Depends(role_of)]
ClinicianKey = Annotated[Role, Depends(clinician_only)]


def _enqueue(name: str, args: list) -> str:
    try:
        return celery_app.send_task(name, args=args).id
    except Exception as e:
        log.error("enqueue_failed", task=name, error=type(e).__name__)
        raise ApiError(503, "unavailable", "task queue unavailable, try again") from e


def _task_or_404(thread_id: uuid.UUID) -> dict:
    row = tasks.get_task(str(thread_id))
    if row is None:
        raise ApiError(404, "not_found", "thread not found")
    return row


# --- routes -------------------------------------------------------------------------------


@app.post("/tasks", status_code=202, response_model=TaskAccepted, responses=errors(404, 409, 503))
def create_task(body: TaskCreate, _: AnyKey) -> TaskAccepted:
    thread_id = str(body.thread_id) if body.thread_id else None
    outcome, t = tasks.claim_for_message(thread_id, body.patient_id)
    if outcome == "conflict":
        raise ApiError(409, "conflict", "thread is busy: wait for the current run or approval")
    if outcome == "not_found":
        raise ApiError(404, "not_found", "thread not found")
    if outcome == "unknown_patient":
        raise ApiError(404, "not_found", "patient not found")
    try:
        task_id = _enqueue(RUN_GRAPH, [t, body.patient_id, body.message])
    except ApiError:
        tasks.set_status(t, "failed")  # not left `queued`, which would block the thread forever
        raise
    log.info("task_enqueued", thread_id=t, task_id=task_id)
    return TaskAccepted(
        thread_id=t, task_id=task_id, status="queued", stream_url=f"/tasks/{t}/stream"
    )


@app.get("/tasks/{thread_id}", response_model=TaskView, responses=errors(404))
def get_task(thread_id: uuid.UUID, _: AnyKey) -> TaskView:
    row = _task_or_404(thread_id)
    t = str(thread_id)
    pending = tasks.list_pending(thread_id=t, limit=1)
    checkpoint = get_checkpointer().get_tuple({"configurable": {"thread_id": t}})
    raw = checkpoint.checkpoint["channel_values"].get("messages", []) if checkpoint else []
    return TaskView(
        thread_id=t,
        patient_id=row["patient_id"],
        status=row["status"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        pending_approval=PendingRef(**{k: pending[0][k] for k in ("approval_id", "action")})
        if pending
        else None,
        messages=[Message(**m) for m in _jsonable("messages", raw, [])],
    )


@app.get(
    "/tasks/{thread_id}/stream",
    response_class=EventSourceResponse,
    responses={200: {"content": {"text/event-stream": {}}}, **errors(404)},
)
async def stream(
    thread_id: uuid.UUID,
    role: AnyKey,
    last_event_id: int = Header(0, alias="Last-Event-ID", ge=0),
) -> EventSourceResponse:
    await asyncio.to_thread(_task_or_404, thread_id)

    async def sse():
        async for e in thread_events(str(thread_id), last_event_id):
            e = patient_view(e) if role == "patient" else e
            yield {"id": str(e["seq"]), "event": e["type"], "data": json.dumps(e)}

    return EventSourceResponse(sse(), ping=15)


@app.post(
    "/tasks/{thread_id}/approve",
    status_code=202,
    response_model=ApprovalAccepted,
    responses={
        200: {
            "model": ApprovalAccepted,
            "description": "duplicate: same decision already recorded",
        },
        **errors(403, 404, 409, 503),
    },
)
def approve(thread_id: uuid.UUID, body: ApprovalIn, _: ClinicianKey):
    t = str(thread_id)
    approval = tasks.get_approval(t, body.approval_id)
    if approval is None:
        raise ApiError(404, "not_found", "approval not found")
    raw = body.model_dump(exclude={"approval_id"})
    try:
        decision = validate_decision(raw, approval["card"])
    except ValueError as e:
        raise ApiError(422, "validation_error", str(e)) from e

    outcome = tasks.decide_approval(t, body.approval_id, decision)
    if outcome == "conflict":
        raise ApiError(409, "conflict", "approval already decided differently")
    if outcome == "duplicate":
        status = tasks.get_task(t)["status"]
        return JSONResponse(
            ApprovalAccepted(thread_id=t, approval_id=body.approval_id, status=status).model_dump()
        )
    # shortcut: if enqueueing fails here the decision is recorded but the thread isn't resumed;
    # the Phase 9 orphan sweeper re-enqueues resume_graph for decided approvals.
    _enqueue(RESUME_GRAPH, [t, body.approval_id, decision])
    log.info(
        "approval_decided", thread_id=t, approval_id=body.approval_id, decision=decision["decision"]
    )
    return ApprovalAccepted(thread_id=t, approval_id=body.approval_id, status="queued")


@app.get("/approvals/pending", responses=errors(403))
def pending_approvals(
    _: ClinicianKey,
    action: str | None = None,
    limit: int = Query(50, ge=1, le=500),
) -> list[dict]:
    return tasks.list_pending(action=action, limit=limit)


def _jsonable(key: str, value, previous):
    """Messages become {role, content}, and only the ones added since the previous checkpoint."""
    if key != "messages":
        return value
    roles = {HumanMessage: "user", AIMessage: "assistant"}
    new = value[len(previous or []) :]
    return [{"role": roles[type(m)], "content": m.content} for m in new if type(m) in roles]


@app.get("/tasks/{thread_id}/history", responses=errors(403, 404))
def history(thread_id: uuid.UUID, _: ClinicianKey) -> list[dict]:
    """Checkpoint timeline, oldest first: the node that runs next and the fields that changed."""
    _task_or_404(thread_id)
    saved = get_checkpointer().list({"configurable": {"thread_id": str(thread_id)}}, limit=500)
    out, prev = [], {}
    for cp in reversed(list(saved)):
        channels = cp.checkpoint["channel_values"]
        values = {k: v for k, v in channels.items() if not k.startswith("branch:")}
        out.append(
            {
                "checkpoint_id": cp.config["configurable"]["checkpoint_id"],
                "step": cp.metadata.get("step"),
                "next_node": next(
                    (k.removeprefix("branch:to:") for k in channels if k.startswith("branch:to:")),
                    None,
                ),
                "ts": cp.checkpoint["ts"],
                "state_diff": {
                    k: _jsonable(k, v, prev.get(k)) for k, v in values.items() if prev.get(k) != v
                },
            }
        )
        prev = values
    return out


# --- health -------------------------------------------------------------------------------


def count_workers() -> int:
    try:
        return len(celery_app.control.ping(timeout=1.0) or [])
    except Exception:
        return 0


def _check(probe) -> str:
    try:
        probe()
        return "ok"
    except Exception:
        return "down"


def _postgres() -> None:
    with get_engine().connect() as conn:
        conn.execute(text("SELECT 1"))


@app.get("/health", response_model=Health, responses={503: {"model": Health}})
def health() -> JSONResponse:
    deps = {
        "postgres": _check(_postgres),
        "redis": _check(lambda: events.redis_client().ping()),
        "chroma": _check(lambda: get_client().heartbeat()),
    }
    workers = count_workers()
    try:
        depth = events.redis_client().llen("graph")  # the Celery queue is a Redis list
    except Exception:
        depth = None
    ok = all(v == "ok" for v in deps.values()) and workers > 0
    body = Health(status="ok" if ok else "degraded", workers=workers, queue_depth=depth, **deps)
    return JSONResponse(body.model_dump(), status_code=200 if ok else 503)
