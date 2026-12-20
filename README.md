# CareFlow: Healthcare Agent Orchestration System

A multi-agent system for **patient intake and triage support**. A supervisor agent hands work to specialist agents (intake, triage, clinical knowledge, scheduling). The system keeps memory across sessions, and any clinically risky action has to be approved by a human clinician before it runs.

> **Free-tier warning:** Gemini's free tier may use your prompts to improve Google products. Use **synthetic patients only**, never real data.

> **Not a medical device.** CareFlow helps clinical staff. It does not diagnose, prescribe, or make final triage decisions. A licensed clinician approves every urgency rating and every action that reaches a patient. See [docs/GUARDRAILS_AND_SAFETY.md](docs/GUARDRAILS_AND_SAFETY.md).

## What it does

1. A patient or front-desk staff member describes symptoms in the Streamlit UI.
2. The **Supervisor** (Gemini) decides which specialist works next.
3. **Intake** (Groq) turns free text into a structured symptom record.
4. **Triage** (Gemini) checks for red flags and proposes an urgency level (ESI 1–5).
5. **Clinical Knowledge** (Gemini + ChromaDB) looks up the relevant guideline passages and cites them.
6. **Scheduling** (Groq) proposes an appointment slot.
7. Before anything clinically meaningful happens (an urgency assignment, a booking, a message to the patient, or an emergency escalation), the graph **pauses** and a clinician approves, edits, or rejects it in the UI.
8. Conversation state is checkpointed in **PostgreSQL** by `thread_id`, and long-term knowledge lives in **ChromaDB**, so a session survives restarts and a returning patient's context can be recalled.

## Screenshots
All patients shown are made up.

**Patient view: emergency.** Rule-based red flags fire before any LLM call. The patient is told to seek emergency care right away, and the chat locks while a clinician reviews.

![Patient symptom check showing an emergency banner](docs/images/patient-emergency.png)

**Clinician approval queue.** Triage proposes an urgency level (ESI) with its rationale and evidence. Nothing reaches the patient until a clinician approves, edits or rejects it.

<img src="docs/images/approval-card.png" alt="Approval card for a proposed ESI 4 triage level" width="560">

**Thread history.** Every step is checkpointed in PostgreSQL. This emergency went supervisor, then escalation, then human review, then finalize.

![Thread history with conversation and step timeline](docs/images/thread-history.png)

## Architecture

```mermaid
flowchart LR
    UI[Streamlit UI] -- REST --> API[FastAPI]
    API -- enqueue --> R[(Redis broker)]
    R --> W[Celery worker]
    W -- runs --> G[LangGraph graph]
    G -- checkpoints --> PG[(PostgreSQL)]
    G -- retrieve/store --> CH[(ChromaDB)]
    G -- LLM calls --> LLM[Gemini / Groq]
    W -- publish events --> PS[(Redis Pub/Sub)]
    PS --> API
    API -- SSE stream --> UI
    UI -- POST /approve --> API
```

Graph shape: `supervisor → {intake | triage | knowledge | scheduling | escalate_to_human | FINISH}`. Every worker returns to the supervisor. Full details are in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Tech stack

| Layer | Tech |
|---|---|
| Orchestration | Python 3.12, LangGraph |
| LLMs | Google Gemini (`google-genai`), Groq (`groq`): both have free tiers |
| Short-term memory | PostgreSQL 16 (LangGraph `PostgresSaver` checkpointer) |
| Long-term memory | ChromaDB |
| Queue | Redis 7 + Celery 5 |
| API | FastAPI + Server-Sent Events |
| Frontend | Streamlit |
| Tooling | uv, Docker Compose, pytest, ruff |

## Prerequisites

- Docker Desktop (with Compose v2)
- Python 3.12+ and [uv](https://docs.astral.sh/uv/)
- A Google Gemini API key (https://aistudio.google.com/apikey) and a Groq API key (https://console.groq.com/keys)

## Quick start

```bash
# 1. Configure secrets
cp .env.example .env          # then fill in GEMINI_API_KEY, GROQ_API_KEY

# 2. Start the infrastructure (Postgres, Redis, ChromaDB)
docker compose up -d postgres redis chroma

# 3. Install dependencies
uv sync

# 4. Create tables (app tables + LangGraph checkpoint tables)
uv run alembic upgrade head
uv run python -m app.memory.setup          # runs checkpointer.setup()

# 5. Seed the clinical knowledge base (sample guidelines) and the mock clinic calendar
uv run python -m app.memory.seed_knowledge
uv run python -m app.memory.seed_slots

# Optional: run a full case through the agents from the terminal (real LLMs)
uv run python -m app.graph.demo                      # routine headache
uv run python -m app.graph.demo --scenario emergency # chest pain red flag

# 6. Run each of these in its own terminal
uv run uvicorn app.api.main:app --reload --port 8000
uv run celery -A app.workers.celery_app worker --loglevel=info -Q graph --pool=solo   # -Q graph is required; --pool=solo on Windows
uv run streamlit run frontend/streamlit_app.py
```

Open http://localhost:8501. The API docs are at http://localhost:8000/docs.

The UI has three pages (sidebar):
- **Symptom check** (patient): chat, live progress, a red banner when red flags fire; it updates by itself while a clinician reviews.
- **Approval queue** (clinician): each proposal with its evidence and citations; approve, edit or reject (a note is required to reject; emergencies can only be acknowledged).
- **Thread history** (clinician): the conversation and its checkpoint timeline.

The UI talks only to the API (`API_URL`, default `http://localhost:8000`) and needs no LLM keys. For the demo one app holds both the patient and clinician keys; a real deployment would serve the pages separately with per-user sign-in.

To run the whole stack in containers instead: `docker compose --profile app up -d --build`.

Postgres is published on host port **5433** (not 5432), so it doesn't clash with another local Postgres.

## Environment variables

| Variable | Purpose |
|---|---|
| `GEMINI_API_KEY` | Google Gemini access |
| `GROQ_API_KEY` | Groq access |
| `GEMINI_MODEL` | Default `gemini-3.5-flash-lite` (supervisor, triage, knowledge). `gemini-3.8-flash` is stronger but was often overloaded on the free tier |
| `GEMINI_FAST_MODEL` | Default `gemini-3.5-flash-lite` (escalation summary, fallbacks) |
| `GROQ_MODEL` | Default `openai/gpt-oss-120b` (intake, scheduling) |
| `GROQ_FAST_MODEL` | Default `openai/gpt-oss-20b` (fallbacks, eval judge) |
| `GEMINI_EMBEDDING_MODEL` | Default `gemini-embedding-001` (ChromaDB; Groq has no embeddings API) |
| `DATABASE_URL` | `postgresql://careflow:careflow@localhost:5433/careflow` |
| `REDIS_URL` | `redis://localhost:6379/0` |
| `CHROMA_HOST` / `CHROMA_PORT` | `localhost` / `8001` |
| `MAX_GRAPH_STEPS` | Recursion limit, default `25` |
| `PHI_REDACTION_ENABLED` | Must be `true` outside local dev |

## Repository layout

```
app/
  api/          FastAPI app, routes, SSE
  graph/        AgentState, graph builder, nodes/
  tools/        Python tools the agents call
  llm/          Provider clients + fallback
  memory/       Postgres checkpointer, Chroma store, ORM models
  safety/       PHI redaction, guardrails
  workers/      Celery app + tasks
  prompts/      Versioned prompt files (see docs/PROMPTS.md)
frontend/       Streamlit app
tests/          unit/, integration/, evals/
docs/           Design docs
```

## Documentation

| Doc | Contents |
|---|---|
| [CLAUDE.md](CLAUDE.md) | Rules for AI coding assistants |
| [TASKS.md](TASKS.md) | Phased build checklist |
| [docs/PRD.md](docs/PRD.md) | Product requirements |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | System and graph design, `AgentState` |
| [docs/AGENT_SPECS.md](docs/AGENT_SPECS.md) | Per-agent specs |
| [docs/PROMPTS.md](docs/PROMPTS.md) | Prompt library |
| [docs/API_AND_EVENTS.md](docs/API_AND_EVENTS.md) | REST + SSE contract |
| [docs/MEMORY_SCHEMA.md](docs/MEMORY_SCHEMA.md) | Postgres + Chroma design |
| [docs/GUARDRAILS_AND_SAFETY.md](docs/GUARDRAILS_AND_SAFETY.md) | HITL, PHI, loop limits |
| [docs/EVALS_AND_TESTING.md](docs/EVALS_AND_TESTING.md) | Test and eval plan |
| [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) | Production runbook |
