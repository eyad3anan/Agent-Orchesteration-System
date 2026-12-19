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
    supervisor -->|FINISH| END
    intake --> supervisor
    knowledge --> supervisor
    triage --> supervisor
    scheduling --> supervisor
    escalation --> END
```

- **Pattern:** supervisor with tool-calling workers. Workers always return to the supervisor.
- **Routing:** the supervisor returns a structured `RouteDecision`; a conditional edge reads `state["next_agent"]`.
- **Guards before the LLM call** (in code, inside the supervisor node):
  1. `red_flags` contains a critical flag → `escalation`
  2. `step_count >= MAX_GRAPH_STEPS - 2` or any `agent_visits[x] > 3` → `escalation`
  3. otherwise ask the LLM
- **Interrupts** (`interrupt()` inside the node, before the side effect): triage (ESI final), scheduling (booking), escalation (clinician acknowledges), message sending. See GUARDRAILS_AND_SAFETY.md.
- **Compile:** `builder.compile(checkpointer=PostgresSaver(pool))`. Invoke with `config={"configurable": {"thread_id": tid}, "recursion_limit": settings.MAX_GRAPH_STEPS}`.

## 4. AgentState (canonical; mirror of `app/graph/state.py`)

```python
from typing import Annotated, Literal, TypedDict
from langgraph.graph.message import add_messages
from langchain_core.messages import AnyMessage
import operator

AgentName = Literal["intake", "triage", "knowledge", "scheduling", "escalation", "FINISH"]


class SymptomRecord(TypedDict, total=False):
    chief_complaint: str
    onset: str  # ISO date or free text ("2 days ago")
    duration_hours: float | None
    severity_0_10: int | None
    symptoms: list[str]
    vitals: dict[str, float]  # e.g. {"hr": 110, "spo2": 93, "temp_c": 38.9}
    history: list[str]  # relevant conditions / meds / allergies
    complete: bool


class TriageProposal(TypedDict):
    esi_level: int  # 1 (most urgent) .. 5
    rationale: str
    red_flags: list[str]
    citations: list[str]  # chroma chunk ids
    confidence: float  # 0..1


class Approval(TypedDict):
    approval_id: str
    action: Literal["assign_esi", "book_appointment", "send_message", "emergency_escalation"]
    decision: Literal["approved", "edited", "rejected"]
    edited_payload: dict | None
    reviewer_id: str
    decided_at: str  # ISO datetime


class AgentState(TypedDict):
    # conversation
    messages: Annotated[list[AnyMessage], add_messages]
    thread_id: str
    patient_id: str | None

    # routing
    next_agent: AgentName
    routing_reason: str
    step_count: int
    agent_visits: dict[str, int]

    # domain data
    symptom_record: SymptomRecord
    red_flags: list[str]
    triage: TriageProposal | None
    retrieved_context: list[dict]  # {chunk_id, text, source, score}
    patient_history_summary: str | None
    proposed_slot: dict | None  # {slot_id, start, clinician, urgency}
    booking: dict | None  # set only after approval

    # HITL
    pending_action: dict | None  # payload shown to the reviewer
    approvals: Annotated[list[Approval], operator.add]

    # control
    status: Literal["running", "awaiting_approval", "escalated", "completed", "failed"]
    errors: Annotated[list[str], operator.add]
    token_usage: dict[str, int]  # per provider
```

Rules:
- Only `add_messages`, `approvals`, and `errors` use reducers. Every other field is overwritten by whichever node returns it.
- PHI may exist in state (it is in our Postgres), but it is redacted when it is serialized into an LLM call.
- Change this schema and `state.py` together, and add an Alembic-style note in the changelog below.

## 5. Event publishing
The worker iterates `graph.stream(..., stream_mode=["updates", "messages", "custom"])` and maps each chunk to an event envelope (see API_AND_EVENTS.md), then `PUBLISH events:{thread_id}`. The last event of each run is always one of `approval_required`, `done`, or `error`.

## 6. Failure handling
| Failure | Behavior |
|---|---|
| LLM 5xx/timeout | Retry ×2 with backoff, then fall back to the other provider (`app/llm/clients.py`) |
| Both providers down / both rate-limited | Node writes to `errors`, supervisor routes to `escalation` |
| Worker crash | `acks_late` re-delivers; the graph resumes from the last checkpoint; side-effect tools check idempotency keys |
| Recursion limit hit | `GraphRecursionError` caught in the task → status `failed`, escalation event published |

## 7. Schema changelog
- v1 (2026-12-19): initial schema.
