# ARCHITECTURE: System & graph blueprint

## 1. Components
| Component | Responsibility | Never does |
|---|---|---|
| Streamlit (`frontend/`) | Patient chat, clinician approval queue, history viewer | Call LLMs or the DB directly |
| FastAPI (`app/api/`) | Validate requests, write `tasks` rows, enqueue Celery, relay SSE, accept approvals | Run the graph |
| Redis | Celery broker + result backend; Pub/Sub channel per thread | Store durable state |
| Celery worker (`app/workers/`) | Run/resume the LangGraph graph, publish events | Serve HTTP |
| LangGraph (`app/graph/`) | Supervisor + workers, tools, interrupts | Talk to the UI |
| PostgreSQL | LangGraph checkpoints, app tables (tasks, approvals, audit_log, patients, slots, outbox) | Vector search |
| ChromaDB | Clinical guideline chunks; per-patient long-term summaries | Source of truth for anything transactional |

## 2. End-to-end data flow

```mermaid
sequenceDiagram
    participant UI as Streamlit
    participant API as FastAPI
    participant Q as Redis (broker)
    participant W as Celery worker
    participant G as LangGraph
    participant PG as Postgres
    participant PS as Redis Pub/Sub

    UI->>API: POST /tasks {patient_id, message}
    API->>PG: INSERT tasks (status=queued)
    API->>Q: run_graph.delay(thread_id, input)
    API-->>UI: 202 {thread_id}
    UI->>API: GET /tasks/{thread_id}/stream (SSE)
    API->>PS: SUBSCRIBE events:{thread_id}
    Q->>W: run_graph
    W->>G: graph.stream(input, config{thread_id})
    loop each node / token
        G->>PG: checkpoint
        W->>PS: PUBLISH event
        PS-->>API: event
        API-->>UI: SSE event
    end
    G-->>W: interrupt(payload)
    W->>PG: INSERT approvals (pending); tasks.status=awaiting_approval
    W->>PS: PUBLISH approval_required
    UI->>API: POST /tasks/{thread_id}/approve {approval_id, decision}
    API->>PG: UPDATE approvals; INSERT audit_log
    API->>Q: resume_graph.delay(thread_id, decision)
    Q->>W: resume_graph
    W->>G: graph.stream(Command(resume=decision), config)
    G-->>W: END
    W->>PG: tasks.status=completed
    W->>PS: PUBLISH done
```

Why it works asynchronously: FastAPI returns `202` right away, and the graph's state lives only in the Postgres checkpoint. Any worker can resume any thread, so a pause for human approval can last minutes or days without holding a process open.

## 3. Graph

```mermaid
flowchart TD
    START --> supervisor
    supervisor -->|route| intake
    supervisor -->|route| triage
    supervisor -->|route| knowledge
    supervisor -->|route| scheduling
    supervisor -->|route / guard| escalation
    supervisor -->|FINISH| finalize
    intake -->|record complete| supervisor
    intake -->|asked a question| END
    triage -->|proposal| human_review
    triage -->|critical flag| supervisor
    knowledge -->|answer| human_review
    scheduling -->|slot| human_review
    scheduling -->|no slots| supervisor
    escalation --> human_review
    human_review -->|"interrupt() ... Command(resume)"| supervisor
    human_review -->|escalation acknowledged| finalize
    finalize --> END
```

- **Pattern:** supervisor + workers. Workers call their tools in code, make one structured LLM call, and route themselves with `Command(goto=...)`.
- **One pause point:** proposal nodes (triage, knowledge, scheduling, escalation) only store `pending_action`; `human_review` is the only node that calls `interrupt()`. LangGraph re-runs an interrupted node from the top on resume, so keeping LLM calls out of `human_review` means the clinician approves exactly what they saw and nothing is generated twice.
- **Runs:** a run starts with a patient message (`new_message_input`, which resets `step_count`). It ends when intake asks a question (`status=awaiting_patient`), at an interrupt (`awaiting_approval`), or at `finalize` (`completed` / `escalated`).
- **Routing:** the supervisor returns a structured `RouteDecision`; a conditional edge reads `state["next_agent"]`.
- **Guards before the LLM call** (in code, inside the supervisor node):
  1. red-flag rules re-run on the patient's raw words every step; any critical flag → `escalation`
  2. `step_count >= MAX_GRAPH_STEPS - 2`, any `agent_visits[x] >= MAX_AGENT_VISITS` (6), or token budget spent → `escalation`
  3. approved ESI 1–2 → `escalation`; rejected ESI → `triage`
  4. otherwise ask the LLM; a choice that isn't allowed in the current state is replaced by a deterministic route (e.g. `knowledge` only while the patient's last message is unanswered, so an answered question is never drafted twice)
- **Interrupts:** only in `human_review`, for `assign_esi`, `book_appointment`, `send_message` and `emergency_escalation`. Side effects (booking, outbox) run after the decision and are idempotent by `{thread_id}:{approval_id}`. See GUARDRAILS_AND_SAFETY.md.
- **Compile:** `builder.compile(checkpointer=PostgresSaver(pool))`. Invoke with `config={"configurable": {"thread_id": tid}, "recursion_limit": settings.MAX_GRAPH_STEPS}`.

## 4. AgentState (canonical; mirror of `app/graph/state.py`)

```python
import operator
from typing import Annotated, Literal, TypedDict

from langchain_core.messages import AnyMessage
from langgraph.graph.message import add_messages

AgentName = Literal["intake", "triage", "knowledge", "scheduling", "escalation", "FINISH"]
ActionName = Literal["assign_esi", "book_appointment", "send_message", "emergency_escalation"]
Status = Literal[
    "running", "awaiting_patient", "awaiting_approval", "escalated", "completed", "failed"
]


class SymptomRecord(TypedDict, total=False):
    chief_complaint: str
    onset: str  # ISO date or free text ("2 days ago")
    duration_hours: float | None
    severity_0_10: int | None
    age_years: float | None  # needed for age-based red flags (e.g. infant fever)
    symptoms: list[str]
    vitals: dict[str, float]  # keys: hr, sbp, dbp, rr, spo2, temp_c
    history: list[str]  # relevant conditions / meds / allergies
    complete: bool


class TriageProposal(TypedDict):
    esi_level: int  # 1 (most urgent) .. 5
    rationale: str
    red_flags: list[str]
    citations: list[str]  # chroma chunk ids
    confidence: float  # 0..1


class PendingAction(TypedDict):
    """What the clinician sees (the `approval_required` event payload, docs/API_AND_EVENTS.md)."""

    approval_id: str
    action: ActionName
    priority: Literal["critical", "high", "normal"]
    proposal: dict
    context: dict
    allowed_decisions: list[str]
    editable_fields: list[str]


class Approval(TypedDict):
    approval_id: str
    action: ActionName
    decision: Literal["approved", "edited", "rejected"]
    edited_payload: dict | None
    reviewer_id: str
    note: str | None
    decided_at: str  # ISO datetime


class AgentState(TypedDict, total=False):
    # conversation
    messages: Annotated[list[AnyMessage], add_messages]  # patient-facing turns only
    thread_id: str
    patient_id: str | None

    # routing
    next_agent: AgentName
    routing_reason: str
    step_count: int  # per run: the run input resets it to 0
    agent_visits: dict[str, int]  # per thread

    # domain data
    symptom_record: SymptomRecord
    red_flags: list[str]
    triage: TriageProposal | None
    retrieved_context: list[dict]  # {chunk_id, text, source, section, score}
    patient_history_summary: str | None
    proposed_slot: dict | None  # {slot_id, start, clinician, urgency, reason}
    # {status: booked|declined|no_slots, ...}; set once, then never rescheduled
    booking: dict | None

    # HITL
    pending_action: PendingAction | None
    approvals: Annotated[list[Approval], operator.add]

    # control
    status: Status
    errors: Annotated[list[str], operator.add]
    token_usage: dict[str, int]  # per provider
```

Rules:
- `tests/unit/test_state_doc_sync.py` fails if this block and `app/graph/state.py` drift apart.
- Only `add_messages`, `approvals`, and `errors` use reducers. Every other field is overwritten by whichever node returns it.
- PHI may exist in state (it is in our Postgres), but it is redacted when it is serialized into an LLM call.
- Change this schema and `state.py` together, and add an Alembic-style note in the changelog below.

## 5. Event publishing
`app/workers/runner.py` iterates `graph.stream(..., stream_mode="updates")`, maps each chunk with `events_from_update` (routing, node_update with field names only, assistant_message, escalated) and publishes via `app/workers/events.py` (Pub/Sub + capped Redis Stream). After the stream it reads the checkpoint: an interrupt → `approvals` row + `approval_required`; otherwise `done` with the final status. The last event of each run is always one of `approval_required`, `done`, or `error`.

`resume_run` resumes only if the thread's pending interrupt has the given `approval_id`, so redelivered or repeated resumes are no-ops.

## 6. Failure handling
| Failure | Behavior |
|---|---|
| LLM 5xx/timeout | Retry ×2 with backoff, then fall back to the other provider (`app/llm/clients.py`) |
| Both providers down / both rate-limited | Node writes to `errors`, supervisor routes to `escalation` |
| Worker crash | `acks_late` re-delivers; the graph resumes from the last checkpoint; side-effect tools check idempotency keys |
| Recursion limit hit | `GraphRecursionError` caught in the task → status `failed`, escalation event published |

## 7. Schema changelog
- v1 (2026-12-19): initial schema.
- v2 (2026-12-19, Phase 4): `age_years` in SymptomRecord, `PendingAction` type, `note` on Approval, `awaiting_patient` status, `human_review` + `finalize` nodes.
