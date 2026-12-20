# AGENT_SPECS: Supervisor & worker specifications

Model IDs come from `app/config.py`; the defaults are listed here. Each agent's prompt is in `app/prompts/` (see PROMPTS.md).

Provider split: **Gemini** handles reasoning- and safety-critical nodes (supervisor, triage, knowledge, escalation). **Groq** (fast open models) handles extraction and transactional nodes (intake, scheduling). Each has the other as its fallback.

Structured output: Gemini uses `response_schema` (Pydantic model). Groq uses `response_format={"type": "json_schema", "strict": true}`, which only `openai/gpt-oss-120b` / `openai/gpt-oss-20b` support among Groq's production models. Every field must be `required` (optional fields as `["type","null"]`) with `additionalProperties: false`. Strict mode can't be combined with tool calling or streaming, so **nodes call tools in code first, then make one structured LLM call**. Output schemas can't contain free-form dicts (strict mode rejects them): use lists of small models, e.g. `vitals: list[Vital{name, value}]`, and convert to the `AgentState` dict in the node.

---

## Supervisor
| | |
|---|---|
| Model | `GEMINI_MODEL` (default `gemini-3.5-flash-lite`; `gemini-3.8-flash` is stronger but often overloaded on the free tier), fallback `GROQ_MODEL` |
| Prompt | `supervisor.v1.md` |
| Output | `RouteDecision {next_agent: AgentName, reason: str}` (structured output) |
| Tools | none |
| Writes | `next_agent`, `routing_reason`, `step_count += 1`, `agent_visits` |

**Responsibilities:** read the state summary (not the full raw history) and pick exactly one next agent or FINISH. Code guards run first; see ARCHITECTURE.md §3 for the exact order.

**Routing rules (code guards run first, in order):**
1. Critical red flag in `red_flags` → `escalation` (no LLM call)
2. Step or visit cap reached → `escalation` (no LLM call)
3. Last approval for `assign_esi` was `rejected` → `triage` (re-propose with the reviewer note)

**LLM routing rules (in the prompt):**
- `symptom_record.complete` is false → `intake`
- Complete record, no `triage` yet → `triage`
- Triage needs guideline evidence, or the patient asked a clinical-info question → `knowledge` (code rejects this pick once the last message is already an answer)
- Triage approved and ESI ≥ 3 with no booking → `scheduling`
- ESI 1–2 approved → `escalation`
- All done, or the patient ended the chat → `FINISH`

---

## Intake agent
| | |
|---|---|
| Model | `GROQ_MODEL` (default `openai/gpt-oss-120b`), fallback `GEMINI_FAST_MODEL` |
| Prompt | `intake.v1.md` |
| Output | `IntakeResult {symptom_record: SymptomRecord, follow_up_question: str \| None}` |
| Tools | `recall_patient_history(patient_id)` |
| Writes | `symptom_record`, `patient_history_summary`, `messages` (follow-up question) |

Extracts structured fields from the conversation and asks **one** follow-up question at a time until `complete=true`. Required fields for complete: chief_complaint, onset or duration, severity. Max 4 follow-up turns, then mark complete with what it has. Never gives advice.

---

## Triage agent
| | |
|---|---|
| Model | `GEMINI_MODEL`, fallback `GROQ_MODEL` |
| Prompt | `triage.v1.md` |
| Output | `TriageProposal` |
| Tools | `check_red_flags(symptom_record)` (deterministic, always called first), `lookup_guideline(query, k)` |
| Writes | `red_flags`, `triage`, `pending_action` |
| **HITL** | `interrupt({"action": "assign_esi", ...})` after the proposal and before it is final |

Runs the deterministic red-flag rules first. If a critical flag fires, it skips the LLM, sets `red_flags`, and returns (the supervisor escalates). Otherwise it proposes an ESI level with a rationale and citations. On `edited`, it adopts the reviewer's ESI. On `rejected`, it clears `triage` and stores the reviewer note in `messages`.

---

## Clinical Knowledge agent
| | |
|---|---|
| Model | `GEMINI_MODEL`, fallback `GROQ_MODEL` |
| Prompt | `knowledge.v1.md` |
| Output | `KnowledgeAnswer {answer: str, citations: list[str], insufficient_evidence: bool}` |
| Tools | `lookup_guideline(query, k=5, filters)` |
| Writes | `retrieved_context`, `messages` |

Answers only from retrieved chunks. Every claim cites a `chunk_id`. If retrieval scores fall below the threshold, it returns `insufficient_evidence=true` and says so. Patient-facing answers are general education, never personal diagnosis.

---

## Scheduling agent
| | |
|---|---|
| Model | `GROQ_MODEL` (default `openai/gpt-oss-120b`), fallback `GEMINI_FAST_MODEL` |
| Prompt | `scheduling.v1.md` |
| Output | `SlotProposal {slot_id, start, clinician, urgency, reason}` |
| Tools | `find_available_slots(urgency, earliest, latest)`, `book_appointment(slot_id, patient_id, idempotency_key)` |
| Writes | `proposed_slot`, `pending_action`, then `booking` |
| **HITL** | `interrupt({"action": "book_appointment", ...})` before `book_appointment` |

Slot windows by approved ESI: ESI 3 → within 24 h, ESI 4 → within 72 h, ESI 5 → within 7 days. It never schedules ESI 1–2 (that goes to escalation). Booking uses `idempotency_key = f"{thread_id}:{approval_id}"`.

---

## Escalation node
| | |
|---|---|
| Model | `GEMINI_FAST_MODEL` (default `gemini-3.5-flash-lite`, summary only); works with no LLM if both providers are down |
| Prompt | `escalation.v1.md` |
| Tools | `send_patient_message(patient_id, template_id)` (HITL-gated, template-only) |
| Writes | `status="escalated"`, `pending_action` |
| **HITL** | `interrupt({"action": "emergency_escalation", ...})`; the clinician must acknowledge |

Builds a short clinician handoff summary (red flags, vitals, timeline). The patient sees a **fixed template** (for example "Please seek emergency care / call your local emergency number now"), never LLM-generated text. The node ends the graph.

---

## Human review node (the only interrupt)
| | |
|---|---|
| Model | none |
| Reads | `pending_action` (set by triage, knowledge, scheduling, escalation) |
| Writes | `approvals` (+1), clears `pending_action`; applies the decision |

Calls `interrupt(pending_action)`, validates the decision (allowed values, reviewer id, edited fields only from `editable_fields`, note required on reject), then:
- `assign_esi`: approved keeps the proposal; edited applies ESI/rationale; rejected clears `triage` (supervisor sends it back to triage with the note)
- `book_appointment`: books with key `{thread_id}:{approval_id}` and tells the patient; rejected → `booking.status=declined`
- `send_message`: writes the (possibly edited) text to the outbox and the chat; rejected → "a clinician will follow up"
- `emergency_escalation`: acknowledged → `status=escalated` → finalize

## Finalize node
No LLM. Sets `completed` (or keeps `escalated`) and saves a short redacted visit summary to `patient_memory`.

---

## Tools reference
| Tool | Side effect | Gated | Notes |
|---|---|---|---|
| `check_red_flags(record, patient_text)` | none | no | Rules in `app/tools/red_flags.yaml`; run by supervisor (every step), intake, triage and escalation |
| `lookup_guideline(query, k, filters)` | none | no | Chroma `clinical_guidelines` |
| `recall_patient_history(patient_id)` | none | no | Chroma `patient_memory`, non-expired only |
| `find_available_slots(urgency, earliest, latest)` | none | no | Mock `slots` table |
| `book_appointment(slot_id, patient_id, thread_id, idempotency_key)` | writes `bookings` + audit | **yes** | Idempotent; called only by `human_review` |
| `send_patient_message(patient_id, template_id, rendered_text, thread_id, idempotency_key)` | writes `outbox` + audit | **yes** | Approved text only; called only by `human_review` |
| `save_patient_summary(patient_id, summary)` | writes Chroma | no | Called at FINISH by the graph, not by an LLM |
