# API_AND_EVENTS: Backend & streaming contract

Base URL: `http://localhost:8000`. All bodies are JSON (UTF-8). Times are ISO-8601 UTC.

**Auth:** header `X-API-Key`. Two keys: `PATIENT_API_KEY` (create/stream) and `CLINICIAN_API_KEY` (approve, pending queue, history; also accepted on the patient endpoints). Endpoints marked 🔒 need the clinician key: the patient key gets `403 forbidden`. The keys are shared per role, not per patient (demo shortcut): thread ids are unguessable UUIDv4s, but switch to per-patient tokens before real use.

Every response carries `Cache-Control: no-store` and `X-Content-Type-Options: nosniff`. FastAPI serves the generated OpenAPI schema at `/docs`; `tests/integration/test_api.py` checks it lists every status below.

**Errors** (all endpoints):
```json
{ "error": { "code": "not_found", "message": "thread not found", "thread_id": "..." } }
```
Codes: `validation_error` (422), `unauthorized` (401), `forbidden` (403), `not_found` (404), `conflict` (409), `unavailable` (503, task queue down), `internal` (500), `http_error` (other framework errors, e.g. 405). `422` bodies add `details: [{loc, msg}]` (never the submitted values, which may be PHI). `rate_limited` (429) is planned for Phase 9.

---

## POST /tasks
Start a new thread, or send a new patient message on an existing one.

Request:
```json
{
  "thread_id": null,
  "patient_id": "pt_123",
  "message": "I've had a bad headache since yesterday",
  "metadata": { "channel": "kiosk" }
}
```
- `thread_id` null → new thread (server generates a UUIDv4).
- `message`: 1–4000 chars after trimming. Unknown fields → `422`. `metadata` is accepted but not stored yet.
- Returns `409 conflict` if the thread is `queued`, `running` or `awaiting_approval` (claimed atomically, so a double submit enqueues once).
- Returns `404` for an unknown `thread_id` or `patient_id`, and for a thread that belongs to a different `patient_id` (its existence isn't revealed).
- Returns `503 unavailable` if the task can't be enqueued; the thread is marked `failed` so the patient can retry.

Response `202`:
```json
{ "thread_id": "9b1e...", "task_id": "celery-uuid", "status": "queued", "stream_url": "/tasks/9b1e.../stream" }
```

## GET /tasks/{thread_id}
```json
{
  "thread_id": "9b1e...",
  "patient_id": "pt_123",
  "status": "awaiting_approval",
  "created_at": "...", "updated_at": "...",
  "pending_approval": { "approval_id": "ap_1", "action": "assign_esi" },
  "messages": [ { "role": "user", "content": "..." }, { "role": "assistant", "content": "..." } ]
}
```
`status` ∈ `queued | running | awaiting_patient | awaiting_approval | escalated | completed | failed`. `awaiting_patient` = intake asked a question; the next `POST /tasks` on the thread answers it.

## GET /tasks/{thread_id}/stream (SSE)
`Content-Type: text/event-stream`. Replays events after `Last-Event-ID` if that header is sent (events are buffered in a Redis Stream `events_log:{thread_id}`, capped at 500 entries, so reconnects don't miss anything), then follows the run live. A heartbeat comment `: ping` is sent every 15 s.

**One stream per run:** the stream closes after a terminal event (`approval_required`/`waiting_for_clinician`, `done`, `error`), or right after the replay if the thread is idle. After sending a message or an approval, reconnect with `Last-Event-ID` to follow the next run (both endpoints set the thread to `queued` first, so the new stream waits for it).

Each SSE message:
```
id: 17
event: node_update
data: {"v":1,"thread_id":"9b1e...","seq":17,"ts":"...","type":"node_update","node":"triage","data":{...}}
```

## POST /tasks/{thread_id}/approve 🔒
Request:
```json
{
  "approval_id": "ap_1",
  "decision": "edited",
  "edited_payload": { "esi_level": 3 },
  "reviewer_id": "nurse_42",
  "note": "Fever + tachycardia, bump to 3"
}
```
- `decision` ∈ `approved | edited | rejected`. `edited_payload` is required when `edited` and validated against the action's payload schema.
- `note` is required when `rejected`.
- Validated against the approval card before anything is recorded: the decision must be in `allowed_decisions`, `edited_payload` may only change `editable_fields`, `esi_level` must be an integer 1–5, `slot_id` must be one of the offered slots, text fields must be non-empty. Invalid → `422`, nothing claimed.
- Idempotent: the decision is claimed atomically (`UPDATE … WHERE decision IS NULL`). Repeating the same `approval_id` with the same decision returns `200` and does nothing. A different decision on an already-decided approval → `409`. Unknown approval (or one from another thread) → `404`.
- Every decision is written to `audit_log` (`approval_decided`, actor = `reviewer_id`).

Response `202`: `{ "thread_id": "...", "approval_id": "ap_1", "status": "queued" }` (`200` with the same shape and the thread's current status for a duplicate).

## GET /approvals/pending 🔒
Query: `?action=assign_esi&limit=50` (`limit` 1–500). Returns an array of approval cards (same shape as the `approval_required` event `data`, plus `created_at` and `thread_id`): `critical` (emergency escalations) first, then `high` (ESI 1–2), then the rest, oldest first within each.

## GET /tasks/{thread_id}/history 🔒
Checkpoint timeline, oldest first (up to 500):
```json
[{ "checkpoint_id": "...", "step": 3, "next_node": "triage", "ts": "...", "state_diff": { "symptom_record": {...} } }]
```
- `next_node`: the node that runs from this checkpoint (`null` when the run ended or paused there; step `-1` is the input checkpoint).
- `state_diff`: only the fields that changed since the previous checkpoint. `messages` lists only the new messages, as `{role, content}`.
- Contains patient data: clinician key only. `404` for an unknown thread.

## GET /health
`{ "status": "ok", "postgres": "ok", "redis": "ok", "chroma": "ok", "workers": 2, "queue_depth": 0 }`. Returns 503 if any dependency is down or no worker answers. `queue_depth` is the number of tasks waiting on the `graph` queue (`null` if Redis is down); scale workers on it.

---

## Event envelope (Redis Pub/Sub → SSE)
Channel: `events:{thread_id}`. Every event:
```json
{
  "v": 1,
  "thread_id": "string",
  "seq": 0,
  "ts": "ISO-8601",
  "type": "string",
  "node": "supervisor | intake | triage | knowledge | scheduling | escalation | null",
  "data": {}
}
```
`seq` increases monotonically per thread (Redis `INCR seq:{thread_id}`). The counter has no TTL (a thread may wait days for approval); the replay buffer `events_log:{thread_id}` keeps the last 500 events and expires 24 h after the last event.

| type | when | `data` |
|---|---|---|
| `run_started` | worker picks up the task | `{ "task_id": "...", "resumed": false }` |
| `approval_resolved` | a resume starts (published before `run_started`) | `{ "approval_id", "decision" }` |
| `routing` | supervisor decides | `{ "next_agent": "triage", "reason": "..." }` |
| `node_started` | node begins. **Not emitted yet** | `{}` |
| `token` | LLM token (patient-facing nodes only). **Not emitted yet:** LLM calls go through `app/llm/clients.py`, not LangChain models, so LangGraph can't stream tokens; `assistant_message` carries the full text | `{ "text": "..." }` |
| `tool_call` | tool invoked. **Not emitted yet** | `{ "tool": "lookup_guideline", "args_redacted": {...} }` |
| `tool_result` | tool returns. **Not emitted yet** | `{ "tool": "...", "summary": "5 chunks" }` |
| `node_update` | node finished | `{ "fields": ["symptom_record"] }` (field names only; no PHI) |
| `approval_required` | graph interrupted | see below |
| `approval_resolved` | resume started | `{ "approval_id", "decision" }` |
| `escalated` | escalation node | `{ "severity": "critical", "red_flags": [...] }` |
| `assistant_message` | message for patient | `{ "content": "..." }` |
| `done` | graph END | `{ "status": "completed" }` |
| `error` | unhandled failure | `{ "code": "llm_unavailable", "message": "..." }` |

### `approval_required` data (human approval payload)
```json
{
  "approval_id": "ap_1",
  "action": "assign_esi",
  "priority": "high",
  "created_at": "...",
  "proposal": {
    "esi_level": 2,
    "rationale": "Chest pain with diaphoresis, consistent with ACS risk [g_0142]",
    "red_flags": ["chest_pain_with_diaphoresis"],
    "citations": ["g_0142"],
    "confidence": 0.7
  },
  "context": {
    "patient_id": "pt_123",
    "symptom_record": { "chief_complaint": "chest pain", "severity_0_10": 8 },
    "retrieved": [ { "chunk_id": "g_0142", "source": "sample_chest_pain_protocol.md", "snippet": "..." } ]
  },
  "allowed_decisions": ["approved", "edited", "rejected"],
  "editable_fields": ["esi_level", "rationale"]
}
```
`proposal` shape per action:
- `assign_esi` → `TriageProposal`
- `book_appointment` → `SlotProposal`
- `send_message` → `{ "template_id", "rendered_text" }`
- `emergency_escalation` → `{ "summary_bullets": [...], "red_flags": [...] }` (only `approved`, i.e. acknowledged, is allowed)

The SSE stream goes to the clinician UI and the patient UI. The patient stream filters out `approval_required` details and sends only `{ "type": "waiting_for_clinician" }`.
