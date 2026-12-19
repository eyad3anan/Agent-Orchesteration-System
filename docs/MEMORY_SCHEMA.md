# MEMORY_SCHEMA: Dual-layer memory design

| Layer | Store | Scope | Lifetime | Used for |
|---|---|---|---|---|
| Short-term | PostgreSQL (LangGraph checkpointer) | one `thread_id` | until thread purge (90 days default) | resuming graphs, HITL pause/resume, crash recovery, history view |
| Transactional | PostgreSQL (app tables) | system | per retention policy | tasks, approvals, audit, bookings, outbox |
| Long-term | ChromaDB | cross-thread | guidelines: until replaced; patient memory: `expires_at` | RAG on guidelines, recalling returning-patient context |

---

## 1. PostgreSQL: LangGraph checkpoints
- Library: `langgraph-checkpoint-postgres` (`PostgresSaver`, sync, inside Celery).
- Connection: `psycopg_pool.ConnectionPool(DATABASE_URL, kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row})`.
- Tables are created by `checkpointer.setup()` (run once via `python -m app.memory.setup`): `checkpoints`, `checkpoint_blobs`, `checkpoint_writes`, `checkpoint_migrations`. **Do not hand-edit them, and do not manage them with Alembic.**
- Key: `(thread_id, checkpoint_ns, checkpoint_id)`. `thread_id` = the `tasks.thread_id` UUID. One patient conversation = one thread.
- A checkpoint is written after every super-step and at every `interrupt()`. This is what makes the HITL pause durable.
- Reading: `graph.get_state(config)` for the current state, `graph.get_state_history(config)` for the history endpoint.
- Purge: the nightly Celery beat task `purge_old_threads` deletes checkpoints for threads whose `tasks.updated_at` is older than `THREAD_RETENTION_DAYS` and whose status is terminal (`completed`, `failed`, `escalated`). It uses `checkpointer.delete_thread(thread_id)`.

## 2. PostgreSQL: app tables (Alembic-managed)

```sql
CREATE TABLE patients (
  patient_id    TEXT PRIMARY KEY,
  display_name  TEXT NOT NULL,          -- PHI, never sent to LLMs
  dob           DATE,
  created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE tasks (
  thread_id     UUID PRIMARY KEY,
  patient_id    TEXT REFERENCES patients,
  status        TEXT NOT NULL CHECK (status IN ('queued','running','awaiting_approval','escalated','completed','failed')),
  celery_task_id TEXT,
  created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX ON tasks (status, updated_at);

CREATE TABLE approvals (
  approval_id   TEXT PRIMARY KEY,
  thread_id     UUID NOT NULL REFERENCES tasks,
  action        TEXT NOT NULL,          -- assign_esi | book_appointment | send_message | emergency_escalation
  priority      TEXT NOT NULL,          -- critical | high | normal
  proposal      JSONB NOT NULL,
  card          JSONB,          -- full approval_required payload (allowed_decisions, editable_fields, context) for the queue and API validation
  decision      TEXT,                   -- null = pending
  edited_payload JSONB,
  reviewer_id   TEXT,
  note          TEXT,
  created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
  decided_at    TIMESTAMPTZ
);
CREATE INDEX ON approvals (decision, priority, created_at);

CREATE TABLE audit_log (
  id            BIGSERIAL PRIMARY KEY,
  thread_id     UUID NOT NULL,
  actor         TEXT NOT NULL,          -- 'agent:triage' | 'user:nurse_42' | 'system'
  event         TEXT NOT NULL,          -- proposal_created | approved | edited | rejected | booked | message_queued | escalated
  payload_hash  TEXT NOT NULL,          -- sha256 of the canonical JSON payload
  payload       JSONB NOT NULL,
  created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);  -- append-only: a trigger rejects UPDATE/DELETE (initial migration)

CREATE TABLE slots    (slot_id TEXT PRIMARY KEY, start_at TIMESTAMPTZ, clinician TEXT, booked BOOLEAN DEFAULT false);
CREATE TABLE bookings (idempotency_key TEXT PRIMARY KEY, slot_id TEXT REFERENCES slots, patient_id TEXT, thread_id UUID, created_at TIMESTAMPTZ DEFAULT now());
CREATE TABLE outbox   (id BIGSERIAL PRIMARY KEY, patient_id TEXT, template_id TEXT, rendered_text TEXT, idempotency_key TEXT UNIQUE, created_at TIMESTAMPTZ DEFAULT now());
```

## 3. ChromaDB: long-term vector memory
Client: `chromadb.HttpClient(host=CHROMA_HOST, port=CHROMA_PORT)`. Embeddings: Gemini `GEMINI_EMBEDDING_MODEL` (default `gemini-embedding-001`; Groq has no embeddings API), computed in our code and passed to Chroma as vectors (`task_type=RETRIEVAL_DOCUMENT` on write, `RETRIEVAL_QUERY` on query). Collections have no embedding function, so tests can inject a fake embedder so the same model is used at write and query time. Distance: cosine.

### Collection `clinical_guidelines`
- **Source:** markdown/PDF guideline files in `data/guidelines/` (sample, public-domain content only).
- **Chunking:** split on headings first, then a recursive split to ~800 tokens with 100-token overlap. Never split a table or numbered list mid-item.
- **Doc metadata:** each file starts with `<!-- specialty: cardiology; doc_version: 2026-12 -->`.
- **Chunk IDs** include the section index, so two sections with the same heading don't collide.
- **ID:** `g_{sha1(source + section_index:section + chunk_index)[:8]}`, so re-ingesting is idempotent (upsert).
- **Metadata:**
  ```json
  { "source": "chest_pain_protocol.md", "section": "Red flags", "specialty": "cardiology",
    "doc_version": "2025-01", "ingested_at": "ISO", "chunk_index": 3, "kind": "guideline" }
  ```
- **Expiry:** none by date. When a new `doc_version` of a source is ingested, delete chunks where `source == X and doc_version != new`.
- **Query:** `k=5`, optional `where={"specialty": ...}`. Drop results with cosine distance > `RETRIEVAL_MAX_DISTANCE` (default 0.35).

### Collection `patient_memory`
- **What is stored:** a **redacted** summary of each completed thread (chief complaint, approved ESI, outcome, booking date). No names, DOB, or contact details. `patient_id` goes in metadata only.
- **Written by:** `save_patient_summary`, called by the graph at FINISH or escalation end (not chosen by an LLM).
- **ID:** `pm_{thread_id}`
- **Metadata:**
  ```json
  { "patient_id": "pt_123", "thread_id": "...", "kind": "visit_summary",
    "esi_level": 3, "created_at": 1734600000, "expires_at": 1766136000 }
  ```
  Timestamps are epoch ints so Chroma `where` filters can compare them.
- **Expiry:** `expires_at = created_at + PATIENT_MEMORY_TTL_DAYS` (default 365). Reads always filter `{"$and": [{"patient_id": pid}, {"expires_at": {"$gt": now}}]}`. The nightly `purge_expired_memory` task deletes rows where `expires_at <= now`.
- **Right to erasure:** `DELETE /patients/{id}/memory` (admin) → `collection.delete(where={"patient_id": id})` + an audit row.

## 4. What goes where (decision table)
| Data | Checkpoint | App table | Chroma |
|---|---|---|---|
| Live conversation messages | ✅ | | |
| Pending/decided approvals | ✅ (in state) | ✅ (queryable queue) | |
| Who approved what | | ✅ audit_log | |
| Booking | ✅ (state.booking) | ✅ bookings (source of truth) | |
| Guideline text | | | ✅ |
| Past-visit recall | | | ✅ (redacted) |
