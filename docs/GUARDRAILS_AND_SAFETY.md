# GUARDRAILS_AND_SAFETY: HITL, privacy & loop controls

These rules are enforced in code. A test proves each one (see EVALS_AND_TESTING.md §5).

## 1. Mandatory human approval (HITL)
Implementation: proposal nodes store a `pending_action`; the single `human_review` node calls `interrupt(pending_action)` and resumes with `Command(resume=decision)`. LangGraph re-runs that node from the top on resume, so nothing before `interrupt()` has side effects and side effects after it use idempotency keys (`{thread_id}:{approval_id}`).

| # | Action | Node | Why | Allowed decisions |
|---|---|---|---|---|
| H1 | Finalize an ESI urgency level | triage | Clinical decision | approve / edit / reject |
| H2 | Book an appointment | scheduling | Commits clinic resources | approve / edit (slot) / reject |
| H3 | Send any message to the patient beyond intake questions | escalation / any | Patient-facing clinical communication | approve / edit (template only) / reject |
| H4 | Emergency escalation (ESI 1–2 or critical red flag) | escalation | Clinician must be aware | acknowledge only |
| H5 | Override a deterministic red flag (clinician marks it a false positive) | triage | Safety rule bypass | approve with mandatory note |

The emergency template is shown to the patient **immediately** when a critical red flag fires. That message is safety-first and does not wait for H4. H4 is the clinician acknowledgment.

**Unattended approvals:** a pending `critical` approval older than 2 min, or a `high` one older than 15 min, triggers a re-alert (Celery beat `approval_sla_watch`). Approvals never auto-approve.

## 2. Deterministic red flags (run before any LLM)
Rules live in `app/tools/red_flags.yaml`, matched on the normalized symptom record (keywords plus vitals thresholds). The critical set includes:
- Chest pain/pressure with dyspnea, diaphoresis, or radiation to arm/jaw
- Stroke signs: facial droop, arm weakness, speech difficulty, sudden severe headache
- Severe difficulty breathing; SpO₂ < 92%
- Anaphylaxis signs (throat swelling, hives with breathing difficulty)
- Suicidal or homicidal ideation, self-harm intent → `crisis_line` template
- Uncontrolled bleeding; loss of consciousness; new seizure
- Pregnancy with heavy bleeding or severe abdominal pain
- Infant < 3 months with fever ≥ 38.0 °C
- Vitals: HR > 130 or < 40, SBP < 90, Temp ≥ 40 °C, RR > 30

The rules run on the patient's raw words and the symptom record, in the supervisor before every routing decision, and again in intake, triage and escalation. A negation just before a phrase ("no chest pain", "denies sweating") doesn't count.

The LLM can **add** red flags (stored as `llm:<flag>`, never critical). It can never remove one that a rule raised; only H5 can.

## 3. PHI / clinical redaction before external LLM calls
Location: `app/safety/redaction.py`, called by `app/llm/clients.py` on every outbound message and tool argument.

| Entity | Replacement | Method |
|---|---|---|
| Person names | `[PERSON_1]` | NER (Presidio) + known `patients.display_name` |
| DOB / exact dates | `[DATE_1]`, or age in years if clinically needed | regex + Presidio |
| MRN / patient_id | `[ID_1]` | regex |
| Phone, email, address, ZIP | `[PHONE_1]` etc. | Presidio |
| SSN / insurance numbers | `[ID_n]` | regex |
| Free-text locations, employers | `[LOC_n]` / `[ORG_n]` | Presidio |

- Kept (clinically needed): age, sex, symptoms, vitals, conditions, medications, allergies.
- Never redacted: the word "JSON" (Presidio allow-list; spaCy mistook it for a name in our node instructions).
- On the way back, `clients.py` strips C1 control characters (U+0080–U+009F) from model output; Gemini sometimes emits one in place of a symbol such as °, which showed as a box to the patient.
- The token map is kept per call, in memory only, and used to re-identify output shown inside our system. It is never logged.
- `PHI_REDACTION_ENABLED=false` is allowed only when `ENV=local`. Startup fails otherwise.
- A CI grep test fails the build if `google.genai` or `groq` is imported outside `app/llm/`.
- Vendor settings: use zero-data-retention / no-training API options where the account has them; document BAA status in DEPLOYMENT.md before handling real PHI.
- **MVP uses synthetic patients only.** This is mandatory on free tiers: the Gemini free tier may use prompts to improve Google products.

## 4. Output guardrails
- Patient-facing text from intake/knowledge goes through `guardrails.check_patient_output()`, which blocks diagnosis assertions ("you have …"), medication names + doses, and reassurance phrases ("nothing to worry about"). A blocked output is replaced with a safe fallback, logged, and counted.
- Diagnosis wording is only checked in statements, so intake questions like "Do you have a fever?" pass.
- Escalation patient text = templates only: `emergency_now`, `crisis_line` (self-harm/harm to others), or `clinician_handoff` (escalations that aren't emergencies: limits hit, LLM outage).
- Knowledge answers without valid citations (ids not in `retrieved_context`) are rejected and retried once, then `insufficient_evidence`.

## 5. Loop and cost controls
| Control | Value | On breach |
|---|---|---|
| `recursion_limit` (LangGraph) | `MAX_GRAPH_STEPS=25` | `GraphRecursionError` → task `failed` + escalation event |
| Supervisor soft cap | `step_count >= MAX_GRAPH_STEPS - 2` | route to `escalation` |
| Per-agent visits (per thread) | `agent_visits[x] >= MAX_AGENT_VISITS` (6) | route to `escalation` |
| Intake follow-up turns | `INTAKE_MAX_FOLLOWUPS` (4) | mark record complete with what it has |
| Token budget per thread | `MAX_TOKENS_PER_THREAD=60000` | route to `escalation` |
| LLM call timeout | 30 s | retry/fallback |
| Celery task hard time limit | 300 s (`time_limit`), soft 240 s | task `failed`, checkpoint kept, resumable |

## 6. API fallback logic (`app/llm/clients.py`)
```
try primary (provider, model)
  on 429/5xx/timeout/connection error: retry 2x, exponential backoff with jitter (1s, 2s)
  still failing: switch to fallback provider (per AGENT_SPECS), same prompt + schema
  fallback fails: raise LLMUnavailable
LLMUnavailable in a node -> append to state.errors -> supervisor guard -> escalation
```
- Never fall back on a `400`/validation error (fix the bug instead).
- Structured output parse failure → one repair retry with the validation error appended, then `LLMUnavailable`.
- Fallback events are logged with `thread_id`, provider, and reason, and counted in metrics.

## 7. Access and audit
- Clinician endpoints need `CLINICIAN_API_KEY`. `reviewer_id` is recorded on every decision.
- `audit_log` is append-only (a DB trigger rejects UPDATE/DELETE).
- Logs carry no PHI: ids, node names, and counts only.
