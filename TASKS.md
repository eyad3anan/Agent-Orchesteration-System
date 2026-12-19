# TASKS.md: Phased build checklist

Work top to bottom. Each phase ends with a check that must pass before you start the next one. Tick items as you finish them (`- [x]`).

## Phase 0: Docs and scaffolding
- [x] Write README, CLAUDE.md, TASKS.md, docs/*
- [x] `git init`, `.gitignore` (include `.env`, `chroma_data/`, `__pycache__/`)
- [x] `uv init`; add dependencies (see CLAUDE.md stack). Presidio is deferred to Phase 3.
- [x] Create the folder skeleton from CLAUDE.md
- [x] `app/config.py` with pydantic-settings; `.env.example`
- [x] ruff + pytest config in `pyproject.toml`

**Check:** `uv run pytest` runs (0 tests) and `uv run ruff check .` is clean.

## Phase 1: Infrastructure
- [x] `docker-compose.yml`: postgres:16, redis:7 (AOF on), chromadb, each with a healthcheck
- [x] Named volumes for postgres, redis, and chroma
- [x] `Dockerfile` for api, worker, and frontend (one image, different commands; services under compose profile `app`, not built yet: needs app code)

**Check:** `docker compose up -d` shows all services healthy.

## Phase 2: Memory layer
- [x] SQLAlchemy models: `tasks`, `approvals`, `audit_log`, `patients` (see MEMORY_SCHEMA.md)
- [x] Alembic initial migration
- [x] `app/memory/checkpointer.py`: `PostgresSaver` from a connection pool; `setup.py` calls `.setup()`
- [x] `app/memory/vector_store.py`: Chroma client, `clinical_guidelines` + `patient_memory` collections
- [x] Chunking + embedding + metadata tagging; `expires_at` filter and a purge job
- [x] `seed_knowledge.py` with sample (public, non-proprietary) guideline text
- [x] Unit tests for chunking and metadata; integration test for upsert/query/expire

**Check:** a checkpoint can be written and read back by `thread_id`, and a Chroma query returns seeded chunks.
- [x] Run `seed_knowledge` with a real `GEMINI_API_KEY` (integration tests use a fake embedder)

## Phase 3: LLM and safety layer
- [x] `app/safety/redaction.py`: PHI redaction (names, DOB, MRN, phone, email, address, SSN) with a reversible token map
- [x] `app/llm/clients.py`: `chat(provider, model, messages, schema=None)` with redaction, retries, timeout, provider fallback (Gemini ↔ Groq), and a client-side rate limiter for the free tiers
- [x] `load_prompt(agent, version)`
- [x] Unit tests: redaction cases, fallback on 5xx or timeout

**Check:** no direct `google.genai`/`groq` imports outside `app/llm/` (grep test).

## Phase 4: LangGraph
- [x] `app/graph/state.py`: `AgentState` exactly as in ARCHITECTURE.md
- [x] Tools: `check_red_flags`, `lookup_guideline`, `recall_patient_history`, `find_available_slots`, `book_appointment`, `send_patient_message`
- [x] Nodes: supervisor (structured routing), intake, triage, knowledge, scheduling, escalation
- [x] HITL: one `human_review` node holds the only `interrupt()`; triage, scheduling, knowledge and escalation propose
- [x] Recursion limit plus a per-agent visit cap that routes to escalation
- [x] `build_graph(checkpointer)`
- [x] Unit tests with fake LLMs for routing, interrupts, and the loop cap

**Check:** a script runs a case end to end, pauses at triage approval, resumes, and reaches FINISH. → `uv run python -m app.graph.demo` (done: routine + emergency, real LLMs)

## Phase 5: Celery + Redis
- [x] Alembic migration: add `awaiting_patient` to the `tasks.status` check constraint
- [x] `celery_app.py` (broker and backend on Redis, `acks_late`, `task_reject_on_worker_lost`)
- [x] `run_graph(thread_id, input)` and `resume_graph(thread_id, decision)`; publish events to `events:{thread_id}`
- [x] Update `tasks.status` (queued → running → awaiting_approval → completed/failed)
- [x] Idempotency: resuming twice with the same `approval_id` is a no-op

**Check:** an integration test enqueues a task, receives events, approves, and the task completes. → `tests/evals/test_worker_live.py` (real worker process) + `tests/integration/test_celery_tasks.py` (eager)

## Phase 6: FastAPI
- [x] `POST /tasks`, `GET /tasks/{thread_id}`, `GET /tasks/{thread_id}/stream` (SSE), `POST /tasks/{thread_id}/approve`, `GET /approvals/pending`, `GET /health`
- [x] Request/response schemas exactly as in API_AND_EVENTS.md
- [x] API-key auth header for the clinician endpoints
- [x] Tests with httpx `AsyncClient`

**Check:** the OpenAPI docs match API_AND_EVENTS.md. → `test_openapi_documents_every_status_the_contract_promises`; end to end over HTTP with a real worker and LLM: `tests/evals/test_api_live.py`. `GET /tasks/{id}/history` moves to Phase 7 with the history viewer.

## Phase 7: Frontend
- [x] Patient intake chat page (streams events)
- [x] Clinician approval queue page: proposal, evidence, and citations; approve/edit/reject
- [x] Thread history viewer (reads checkpoints)
- [x] Red-flag banner when the escalation node fires

**Check:** a manual demo of the full flow in the browser. → done with Playwright against the real API, worker and LLMs: emergency (banner → acknowledge → `escalated`) and routine (follow-up question → ESI edited 4→5 → booking approved → patient page updated itself). `GET /tasks/{id}/history` was added here. Page logic is unit-tested with Streamlit `AppTest` (`tests/unit/test_frontend_pages.py`).

## Phase 8: Testing and evals
- [x] Golden routing set (≥40 cases) and a routing-accuracy script
- [x] Red-flag recall set (must reach 100% on the critical set)
- [x] Groundedness check: knowledge answers cite retrieved chunk ids
- [x] HITL integration tests: pause, resume, reject, edit, double-approve, worker crash mid-run
- [x] CI workflow: lint + unit on every push; integration on PRs

**Check:** the thresholds in EVALS_AND_TESTING.md are met. → met (see EVALS_AND_TESTING.md §6). Not done: ESI-accuracy and patient-output safety sets; the CI workflow is written but has not run on GitHub (no remote yet).

## Phase 9: Production hardening
- [x] Production compose file, secrets handling, and resource limits (DEPLOYMENT.md)
- [x] Structured logs, `/health` deep checks, Flower for Celery
- [x] Orphaned-thread sweeper (periodic Celery beat task)
- [ ] Runbook dry-run (not done: the prod image build started and the stack came up, but the smoke test was stopped to free disk space; the image needs ~7 GB while building. Run DEPLOYMENT.md §7 on CI or a cloud machine)
