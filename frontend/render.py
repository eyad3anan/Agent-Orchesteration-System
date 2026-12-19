"""Pure helpers for the Streamlit pages: no Streamlit imports, so they are unit-tested."""

import re

ESI = {1: "Resuscitation", 2: "Emergent", 3: "Urgent", 4: "Less urgent", 5: "Non-urgent"}
PRIORITY = {"critical": "🔴 Critical", "high": "🟠 High", "normal": "⚪ Normal"}
STEPS = {
    "intake": "Reviewing what you told us…",
    "triage": "Assessing how urgent this is…",
    "knowledge": "Looking up clinical guidance…",
    "scheduling": "Finding appointment times…",
    "escalation": "Alerting a clinician…",
}
_MD_SPECIAL = re.compile(r"([\\`*_{}\[\]()#+\-.!|<>~$])")


def plain(text: str) -> str:
    """LLM output is untrusted: escape markdown so links, images, HTML and math render literally."""
    return _MD_SPECIAL.sub(r"\\\1", text)


def esi_label(level: int) -> str:
    return f"ESI {level} · {ESI.get(level, 'Unknown')}"


def priority_label(priority: str) -> str:
    return PRIORITY.get(priority, priority)


def step_text(agent: str) -> str | None:
    return STEPS.get(agent)


def humanize(flag_id: str) -> str:
    return flag_id.replace("_", " ")


def new_chat() -> dict:
    return {
        "thread_id": None,
        "messages": [],
        "last_seq": 0,
        "status": None,
        "progress": None,
        "banner": None,
        "error": None,
    }


def apply_event(chat: dict, e: dict) -> dict:
    """Fold one stream event into the patient chat state. Replayed events are ignored."""
    if e["seq"] <= chat["last_seq"]:
        return chat
    chat["last_seq"] = e["seq"]
    data, kind = e["data"], e["type"]
    if kind == "run_started":
        chat["status"], chat["error"] = "running", None
    elif kind == "routing":
        chat["progress"] = step_text(data.get("next_agent", ""))
    elif kind == "assistant_message":
        chat["messages"].append({"role": "assistant", "content": data["content"]})
    elif kind == "escalated":
        flags = ", ".join(humanize(f) for f in data.get("red_flags", []))
        if data.get("severity") == "critical":
            text = "Possible emergency. Call your local emergency number or go to the nearest emergency department now."
            chat["banner"] = {
                "level": "error",
                "text": f"{text} Warning signs: {flags}." if flags else text,
            }
        else:
            chat["banner"] = {
                "level": "warning",
                "text": "A clinician has been alerted and will review your case.",
            }
    elif kind == "waiting_for_clinician":
        chat["status"], chat["progress"] = "awaiting_approval", None
    elif kind == "done":
        chat["status"], chat["progress"] = data.get("status"), None
    elif kind == "error":
        chat["status"], chat["progress"] = "failed", None
        chat["error"] = (
            "Something went wrong on our side. Please try again, or call the clinic if your symptoms are urgent."
        )
    return chat
