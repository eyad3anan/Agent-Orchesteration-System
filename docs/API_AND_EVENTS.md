# API_AND_EVENTS: Backend & streaming contract

Base URL: `http://localhost:8000`. All bodies are JSON (UTF-8). Times are ISO-8601 UTC.

**Auth:** header `X-API-Key`. Two keys: `PATIENT_API_KEY` (create/stream) and `CLINICIAN_API_KEY` (approve, pending queue, history). Endpoints marked 🔒 need the clinician key.

**Errors** (all endpoints):
```json
{ "error": { "code": "not_found", "message": "thread not found", "thread_id": "..." } }
```
Codes: `validation_error` (422), `unauthorized` (401), `not_found` (404), `conflict` (409), `rate_limited` (429), `internal` (500).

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
- `message`: 1–4000 chars.
- Returns `409 conflict` if the thread is `running` or `awaiting_approval`.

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
`Content-Type: text/event-stream`. Replays events from `last_event_id` if the `Last-Event-ID` header is sent (events are buffered in a Redis Stream `events_log:{thread_id}`, capped at 500 entries, so reconnects don't miss anything). A heartbeat comment `: ping` is sent every 15 s.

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
- Idempotent: repeating the same `approval_id` with the same decision returns `200` and does nothing. A different decision on an already-decided approval → `409`.

Response `202`: `{ "thread_id": "...", "approval_id": "ap_1", "status": "running" }`

## GET /approvals/pending 🔒
Query: `?action=assign_esi&limit=50`. Returns an array of approval cards (same shape as the `approval_required` event `data`), oldest first, with ESI 1–2 and `emergency_escalation` sorted on top.

## GET /tasks/{thread_id}/history 🔒
Checkpoint list: `[{ "checkpoint_id", "node", "ts", "state_diff" }]`.

## GET /health
`{ "status": "ok", "postgres": "ok", "redis": "ok", "chroma": "ok", "workers": 2 }`. Returns 503 if any dependency is down.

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
| `node_started` | node begins | `{}` |
| `token` | LLM token (patient-facing nodes only). **Not emitted yet:** LLM calls go through `app/llm/clients.py`, not LangChain models, so LangGraph can't stream tokens; `assistant_message` carries the full text | `{ "text": "..." }` |
| `tool_call` | tool invoked | `{ "tool": "lookup_guideline", "args_redacted": {...} }` |
| `tool_result` | tool returns | `{ "tool": "...", "summary": "5 chunks" }` |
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
