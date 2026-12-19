"""Pure frontend helpers: escaping LLM text, the event reducer, labels."""

from frontend.render import apply_event, esi_label, new_chat, plain, priority_label, step_text


def ev(seq, type_, data=None, node=None):
    return {"seq": seq, "type": type_, "data": data or {}, "node": node}


def test_plain_neutralises_markdown_links_html_and_math():
    out = plain("[click](http://evil) <b>x</b> **bold** $x$ # h")
    assert "\\[click\\]\\(http://evil\\)" in out and "\\<b\\>" in out and "\\$x\\$" in out


def test_plain_keeps_ordinary_text_and_newlines():
    assert plain("Hello\nHow bad is it") == "Hello\nHow bad is it"


def test_reducer_builds_transcript_status_and_banner():
    chat = new_chat()
    for e in [
        ev(1, "run_started"),
        ev(2, "assistant_message", {"content": "Please seek emergency care now."}, "escalation"),
        ev(
            3,
            "escalated",
            {"severity": "critical", "red_flags": ["chest_pain_radiating"]},
            "escalation",
        ),
        ev(4, "waiting_for_clinician"),
    ]:
        apply_event(chat, e)
    assert chat["messages"] == [{"role": "assistant", "content": "Please seek emergency care now."}]
    assert chat["status"] == "awaiting_approval" and chat["last_seq"] == 4
    assert chat["banner"]["level"] == "error" and "chest pain radiating" in chat["banner"]["text"]


def test_reducer_ignores_replayed_events():
    chat = new_chat()
    apply_event(chat, ev(1, "assistant_message", {"content": "hi"}))
    apply_event(chat, ev(1, "assistant_message", {"content": "hi"}))
    assert len(chat["messages"]) == 1


def test_reducer_done_error_and_progress():
    chat = new_chat()
    apply_event(chat, ev(1, "routing", {"next_agent": "triage"}, "supervisor"))
    assert chat["progress"] == step_text("triage")
    apply_event(chat, ev(2, "done", {"status": "awaiting_patient"}))
    assert chat["status"] == "awaiting_patient" and chat["progress"] is None
    apply_event(chat, ev(3, "error", {"code": "internal", "message": "boom"}))
    assert chat["status"] == "failed" and chat["error"]


def test_non_critical_escalation_is_a_warning():
    chat = apply_event(new_chat(), ev(1, "escalated", {"severity": "high", "red_flags": []}))
    assert chat["banner"]["level"] == "warning"


def test_labels_carry_text_not_just_colour():
    assert esi_label(2) == "ESI 2 · Emergent"
    assert priority_label("critical").endswith("Critical") and priority_label("normal").endswith(
        "Normal"
    )
