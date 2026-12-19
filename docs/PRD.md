# PRD: CareFlow (Healthcare Intake & Triage Support)

## 1. Problem
Front-desk and triage nurses spend a lot of each shift collecting symptoms, checking them against protocols, and booking follow-ups. Single-chatbot tools either hallucinate clinical advice or can't act. Clinics need an assistant that can coordinate several steps, cite its sources, remember context, and **always defer to a clinician** on decisions.

## 2. Domain
Outpatient and urgent-care **patient intake and triage support**. Out of scope: inpatient care, prescribing, diagnosis, billing, and insurance.

## 3. Target users
| User | Need |
|---|---|
| **Patient** (via kiosk/web) | Describe symptoms in plain language, get next steps, get booked |
| **Triage nurse** (primary) | Review proposed urgency and red flags with evidence; approve, edit, or reject fast |
| **Front-desk staff** | See booked slots and the escalation queue |
| **Clinic admin** | Audit trail of every AI proposal and human decision |

## 4. Core features (MVP)
1. **Conversational intake:** free text → structured symptom record (chief complaint, onset, severity 0–10, duration, vitals if given, relevant history).
2. **Supervisor delegation:** one supervisor routes between 4 worker agents and ends the run.
3. **Red-flag detection:** a deterministic rule set plus LLM review; any hit escalates immediately.
4. **Urgency proposal:** ESI level 1–5 with rationale and guideline citations.
5. **Guideline retrieval (RAG):** answers grounded in ChromaDB chunks with citation ids.
6. **Scheduling:** proposes slots that match urgency; books only after approval.
7. **Human-in-the-loop:** graph pauses; the clinician sees the proposal and approves, edits, or rejects; the graph resumes.
8. **Persistent memory:** thread state survives restarts (Postgres); returning-patient summaries are recalled (Chroma).
9. **Live streaming:** node-by-node progress and tokens streamed to the UI over SSE.
10. **Audit log:** every gated proposal and decision, with who decided and when.

## 5. Explicitly NOT in MVP
- Real EHR integration (FHIR); use a mock patient store
- Real calendar integration; use a mock slot table
- SMS/email delivery (`send_patient_message` writes to an outbox table only)
- Multi-tenant clinics, SSO, fine-grained RBAC (single API key per role)
- Voice input, multilingual support
- Fine-tuning or a custom model

## 6. User stories & acceptance criteria
| # | Story | Acceptance criteria |
|---|---|---|
| US1 | As a patient I describe symptoms and get guided next steps | Intake record created within 3 turns for golden cases; patient never sees a diagnosis or dose |
| US2 | As a nurse I review a proposed ESI level | Graph pauses before ESI is final; approval card shows ESI, rationale, red flags, citations; approve/edit/reject resumes within 2 s |
| US3 | As a nurse I am alerted on red flags | Any critical red flag (chest pain + dyspnea, stroke signs, suicidal ideation, anaphylaxis, etc.) routes to escalation 100% of the time on the eval set |
| US4 | As staff I book a follow-up | Booking only happens after approval; slot urgency matches the approved ESI |
| US5 | As a returning patient my history is recalled | Prior summary retrieved by `patient_id` and shown to triage |
| US6 | As an admin I audit decisions | Every interrupt and every decision has an `audit_log` row with actor, timestamp, and payload hash |
| US7 | System survives a crash | Killing the worker mid-run and restarting resumes from the last checkpoint with no duplicate bookings |

## 7. Non-functional requirements
- **Safety:** PHI redacted before every external LLM call; recursion limit enforced; graceful fallback between providers.
- **Latency:** first SSE event < 1.5 s after `POST /tasks`; full run to first approval < 20 s (p90).
- **Reliability:** no lost tasks on a worker restart (`acks_late`); idempotent resume.
- **Observability:** every log line carries `thread_id`; Flower for queues.

## 8. Success metrics
- Supervisor routing accuracy ≥ 90% on the golden set
- Critical red-flag recall = 100%; overall red-flag recall ≥ 95%
- Knowledge answers: ≥ 95% have valid citations; 0 uncited clinical claims in the eval set
- Nurse approves without edit in ≥ 70% of demo cases

## 9. Risks
| Risk | Mitigation |
|---|---|
| LLM under-triages | Deterministic red-flag rules run first; human approval is mandatory |
| PHI leak to a vendor | Redaction layer + grep test that blocks direct SDK imports |
| Agent loops / cost blowup | Recursion limit + per-node visit cap + token budget per thread |
| Scope creep | This document's §5 is the boundary; changes need a PRD edit first |
