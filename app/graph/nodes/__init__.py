"""Graph node names (CLAUDE.md naming). Import these, never hard-code the strings."""

SUPERVISOR = "supervisor"
INTAKE = "intake"
TRIAGE = "triage"
KNOWLEDGE = "knowledge"
SCHEDULING = "scheduling"
ESCALATION = "escalation"
HUMAN_REVIEW = "human_review"
FINALIZE = "finalize"

WORKERS = (INTAKE, TRIAGE, KNOWLEDGE, SCHEDULING, ESCALATION)
