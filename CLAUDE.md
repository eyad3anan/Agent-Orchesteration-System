# CLAUDE.md: Rules for AI coding assistants

Read this file before you change anything. If a rule here conflicts with a doc in `/docs`, this file wins; then fix the doc.

## Project in one paragraph
CareFlow is a healthcare intake and triage **support** system. A LangGraph supervisor sends work to worker agents (intake, triage, knowledge, scheduling). The graph runs inside Celery workers. Its state is checkpointed to PostgreSQL, long-term knowledge lives in ChromaDB, and events stream to Streamlit through Redis Pub/Sub and FastAPI SSE. Clinically meaningful actions always pause for human approval.

## Tech stack (do not substitute)
- Python 3.12, managed with **uv** (`uv add`, never `pip install`)
- LangGraph for orchestration. Do not use LangChain `AgentExecutor`, CrewAI, or AutoGen.
- LLM providers: **Google Gemini** (`google-genai` SDK) and **Groq** (`groq` SDK), called through `app/llm/clients.py` only. No Anthropic or OpenAI SDKs.
- Embeddings: Gemini `gemini-embedding-001` (Groq has no embeddings endpoint)
- PostgreSQL 16 + `langgraph-checkpoint-postgres`, SQLAlchemy 2 + Alembic for app tables
- ChromaDB (HTTP client mode) for vectors
- Redis 7 + Celery 5
- FastAPI + `sse-starlette`
- Streamlit for the frontend
- pytest, pytest-asyncio, ruff

## Folder structure
```
app/api/            FastAPI routes, request/response schemas, SSE
app/graph/state.py  AgentState TypedDict (single source of truth)
app/graph/builder.py  build_graph(checkpointer) -> CompiledGraph
app/graph/nodes/    one file per node: supervisor, intake, triage, knowledge, scheduling, escalation, human_review, finalize
app/tools/          plain Python functions called by node code (not by the LLM); no LLM calls inside tools
app/llm/            client factory, provider fallback, structured output helpers
app/memory/         checkpointer.py, vector_store.py, models.py (ORM), setup.py
app/safety/         redaction.py, guardrails.py
app/workers/        celery_app.py, tasks.py
app/prompts/        <agent>.v<N>.md prompt files
app/config.py       pydantic-settings Settings; the only place env vars are read
frontend/           streamlit_app.py
tests/unit|integration|evals/
```

## Naming conventions
- Modules and functions: `snake_case`. Classes: `PascalCase`. Constants: `UPPER_SNAKE`.
- Graph node names are string constants in `app/graph/nodes/__init__.py`: `SUPERVISOR`, `INTAKE`, `TRIAGE`, `KNOWLEDGE`, `SCHEDULING`, `ESCALATION`, `HUMAN_REVIEW`, `FINALIZE`.
- Tools are verbs: `lookup_guideline`, `check_red_flags`, `find_available_slots`, `book_appointment`.
- Celery tasks: `run_graph`, `resume_graph`.
- Redis channels: `events:{thread_id}`.
- Prompt files: `app/prompts/{agent}.v{N}.md`. Never edit a released version; add `v{N+1}`.

## Commands
```bash
docker compose up -d postgres redis chroma
uv sync
uv run alembic upgrade head
uv run python -m app.memory.setup
uv run python -m app.memory.seed_knowledge   # needs GEMINI_API_KEY
uv run python -m app.memory.seed_slots
uv run python -m app.graph.demo [--scenario emergency]   # real LLMs, end to end
uv run uvicorn app.api.main:app --reload --port 8000
uv run celery -A app.workers.celery_app worker -l info -Q graph --pool=solo   # -Q graph: tasks are routed there
uv run streamlit run frontend/streamlit_app.py
uv run pytest tests/unit                  # fast, no network
uv run pytest tests/integration           # needs docker services; uses its own careflow_test DB + Redis DB 1
uv run pytest tests/evals -m evals        # calls real LLMs, costs money
uv run ruff check . && uv run ruff format .
```

## Hard architectural rules (never break these)
1. **Every graph is compiled with a PostgreSQL checkpointer.** Never use `MemorySaver` outside unit tests. Every invocation passes `config={"configurable": {"thread_id": ...}}`.
2. **HITL is enforced in the graph, not the UI.** Proposal nodes only set `pending_action`; `human_review` is the ONLY node that calls `interrupt()`, and gated side effects run after the decision with idempotency keys. Never put an LLM call or side effect before `interrupt()`. Resume only with `Command(resume=...)` from `resume_graph`.
3. **No PHI reaches an external LLM unredacted.** All LLM calls go through `app/llm/clients.py`, which runs `app/safety/redaction.py` first. Do not import `google.genai`/`groq` anywhere else.
4. **The recursion limit is always set** (`recursion_limit=settings.MAX_GRAPH_STEPS`). Supervisor loops end in `ESCALATION`, never in an exception the user can't see.
5. **The graph never runs in the FastAPI process.** FastAPI enqueues Celery tasks and streams events, nothing more.
6. **`AgentState` lives only in `app/graph/state.py`** and matches `docs/ARCHITECTURE.md`. If you change one, change the other in the same commit.
7. **Prompts live in `app/prompts/`**, not in Python strings. Load them with `load_prompt(agent, version)`.
8. **Structured outputs only** for routing and triage decisions (Pydantic models). Never parse free text to make a routing decision.
9. **Tools are deterministic and side-effect free**, except `book_appointment` and `send_patient_message`, which only `human_review` may call.
9a. **Red-flag rules run before any LLM**: the supervisor re-checks the patient's raw words every step. Never route on LLM output alone when a rule could decide.
10. **Tools are called by node code, not by the LLM.** Nodes call the tools themselves, then make one structured-output LLM call. Groq strict `json_schema` doesn't work together with tool calling or streaming.
11. **Never let an LLM output a diagnosis or a medication dose to the patient.** Triage proposes an ESI level and red flags for a clinician to review.
12. Every gated action and every approval decision is written to the `audit_log` table.

## Coding style
- Type hints everywhere. Pydantic v2 for every I/O schema.
- Async in FastAPI for streaming (SSE uses `redis.asyncio`). Routes that only make blocking DB calls are plain `def`, which FastAPI runs in its thread pool; never call blocking code from an `async def` route without `asyncio.to_thread`. Sync is fine inside Celery tasks.
- Keep functions small. Don't add abstractions or config nobody asked for.
- Log with `structlog`, as JSON, and never log PHI (log `thread_id` and ids only).

## Before you say a task is done
- `uv run ruff check .` passes
- `uv run pytest tests/unit` passes
- If you touched the graph or HITL: `uv run pytest tests/integration` passes
- Tick the item in `TASKS.md`
