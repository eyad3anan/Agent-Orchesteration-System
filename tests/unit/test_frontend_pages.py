"""Streamlit pages rendered headless with AppTest; the API client is a scripted fake."""

import pytest
from streamlit.testing.v1 import AppTest

from frontend.api_client import ApiError

ESI_CARD = {
    "approval_id": "ap_esi",
    "thread_id": "11111111-2222-3333-4444-555555555555",
    "action": "assign_esi",
    "priority": "normal",
    "created_at": "2026-12-19T10:00:00+00:00",
    "proposal": {
        "esi_level": 4,
        "rationale": "mild [g_1]",
        "red_flags": [],
        "citations": ["g_1"],
        "confidence": 0.8,
    },
    "context": {
        "symptom_record": {"chief_complaint": "headache"},
        "retrieved": [
            {"chunk_id": "g_1", "source": "headache.md", "snippet": "Most headaches are benign"}
        ],
    },
    "allowed_decisions": ["approved", "edited", "rejected"],
    "editable_fields": ["esi_level", "rationale"],
}
EMERGENCY_CARD = ESI_CARD | {
    "approval_id": "ap_em",
    "action": "emergency_escalation",
    "priority": "critical",
    "proposal": {
        "summary_bullets": ["chest pain"],
        "red_flags": ["chest_pain_radiating"],
        "patient_message": "Go now",
        "reason": "rule",
    },
    "context": {"template_id": "emergency_now"},
    "allowed_decisions": ["approved"],
    "editable_fields": [],
}


class FakeClient:
    def __init__(
        self, events=(), cards=(), send_error=None, approve_error=None, task=None, history=()
    ):
        self._events, self.cards, self.calls = list(events), list(cards), []
        self.send_error, self.approve_error = send_error, approve_error
        self._task, self._history = task, list(history)

    def send_message(self, text, thread_id=None, patient_id=None):
        self.calls.append(("send", text, thread_id))
        if self.send_error:
            raise self.send_error
        return {"thread_id": "t-1", "status": "queued"}

    def events(self, thread_id, after=0):
        self.calls.append(("events", thread_id, after))
        out, self._events = [e for e in self._events if e["seq"] > after], []
        return iter(out)

    def pending(self, action=None, limit=50):
        return [c for c in self.cards if action in (None, c["action"])][:limit]

    def approve(
        self, thread_id, approval_id, decision, reviewer_id, edited_payload=None, note=None
    ):
        self.calls.append(
            ("approve", thread_id, approval_id, decision, reviewer_id, edited_payload, note)
        )
        if self.approve_error:
            raise self.approve_error
        return {"status": "queued"}

    def task(self, thread_id):
        if self._task is None:
            raise ApiError(404, "not_found", "thread not found")
        return self._task

    def history(self, thread_id):
        return self._history


def page(view: str, role: str, client: FakeClient) -> AppTest:
    at = AppTest.from_string(
        f"from frontend.views import {view}\n{view}.render()\n", default_timeout=10
    )
    at.session_state[f"client:{role}"] = client
    return at.run()


def ev(seq, type_, data=None, node=None):
    return {"seq": seq, "type": type_, "data": data or {}, "node": node}


def texts(elements) -> str:
    return " ".join(e.value for e in elements)


# --- patient ------------------------------------------------------------------------------


def test_patient_first_visit_shows_safety_notice_and_empty_state():
    at = page("patient", "patient", FakeClient())
    assert "emergency number" in texts(at.info)  # prominent, not a grey caption
    assert "Describe your symptoms" in texts(at.markdown)
    assert not at.chat_input[0].disabled


def test_patient_message_is_sent_and_reply_shown_escaped():
    client = FakeClient(
        events=[
            ev(1, "run_started"),
            ev(2, "assistant_message", {"content": "How bad is it? [link](http://x)"}, "intake"),
            ev(3, "done", {"status": "awaiting_patient"}),
        ]
    )
    at = page("patient", "patient", client)
    at.chat_input[0].set_value("I have a headache").run()
    assert ("send", "I have a headache", None) in client.calls
    assert [m.name for m in at.chat_message] == ["user", "assistant"]
    assert "\\[link\\]\\(http://x\\)" in texts(at.markdown)  # rendered literally, not as a link
    assert not at.chat_input[0].disabled


def test_patient_emergency_shows_banner_and_waits_for_clinician():
    client = FakeClient(
        events=[
            ev(
                1, "assistant_message", {"content": "Please seek emergency care now."}, "escalation"
            ),
            ev(
                2,
                "escalated",
                {"severity": "critical", "red_flags": ["chest_pain_radiating"]},
                "escalation",
            ),
            ev(3, "waiting_for_clinician"),
        ]
    )
    at = page("patient", "patient", client)
    at.chat_input[0].set_value("crushing chest pain").run()
    assert "chest pain radiating" in texts(at.error)
    assert "clinician is reviewing" in texts(at.info)
    assert at.chat_input[0].disabled


def test_patient_busy_thread_and_unreachable_api_are_explained():
    at = page("patient", "patient", FakeClient(send_error=ApiError(409, "conflict", "busy")))
    at.chat_input[0].set_value("hello").run()
    assert "still working" in texts(at.warning)
    at = page(
        "patient",
        "patient",
        FakeClient(send_error=ApiError(0, "unreachable", "The CareFlow API is not reachable.")),
    )
    at.chat_input[0].set_value("hello").run()
    assert "not reachable" in texts(at.error) and not at.exception


# --- clinician ----------------------------------------------------------------------------


def test_queue_empty_state():
    at = page("clinician", "clinician", FakeClient())
    assert "No approvals waiting" in texts(at.success)


def test_esi_card_shows_evidence_and_approves():
    client = FakeClient(cards=[ESI_CARD])
    at = page("clinician", "clinician", client)
    assert any("ESI 4" in m.value for m in at.metric)
    assert "Most headaches are benign" in texts(at.caption)
    at.button(key="FormSubmitter:form_ap_esi-Submit decision").click().run()
    assert (
        "approve",
        ESI_CARD["thread_id"],
        "ap_esi",
        "approved",
        "clinician_demo",
        None,
        None,
    ) in client.calls
    assert "Recorded" in texts(at.success)


def test_editing_sends_only_changed_fields():
    client = FakeClient(cards=[ESI_CARD])
    at = page("clinician", "clinician", client)
    at.radio(key="d_ap_esi").set_value("edited")
    at.selectbox(key="esi_ap_esi").set_value(3)
    at.button(key="FormSubmitter:form_ap_esi-Submit decision").click().run()
    assert client.calls[-1][3:6] == ("edited", "clinician_demo", {"esi_level": 3})


def test_reject_without_note_is_blocked_before_calling_the_api():
    client = FakeClient(cards=[ESI_CARD])
    at = page("clinician", "clinician", client)
    at.radio(key="d_ap_esi").set_value("rejected")
    at.button(key="FormSubmitter:form_ap_esi-Submit decision").click().run()
    assert not [c for c in client.calls if c[0] == "approve"]
    assert "note" in texts(at.error).lower()


def test_emergency_card_can_only_be_acknowledged():
    at = page("clinician", "clinician", FakeClient(cards=[EMERGENCY_CARD]))
    assert "chest pain radiating" in texts(at.error)
    assert not at.radio  # no decision choice
    assert at.button(key="FormSubmitter:form_ap_em-Acknowledge")


@pytest.mark.parametrize(
    ("error", "shown"),
    [
        (ApiError(409, "conflict", "x"), "already decided"),
        (ApiError(422, "validation_error", "esi_level must be an integer 1-5"), "integer 1-5"),
    ],
)
def test_approve_errors_are_explained(error, shown):
    at = page("clinician", "clinician", FakeClient(cards=[ESI_CARD], approve_error=error))
    at.button(key="FormSubmitter:form_ap_esi-Submit decision").click().run()
    assert shown in texts(at.warning) + texts(at.error) and not at.exception


# --- history ------------------------------------------------------------------------------


def test_history_shows_conversation_and_timeline():
    task = {
        "status": "escalated",
        "messages": [{"role": "user", "content": "chest pain"}],
        "pending_approval": None,
        "updated_at": "2026-12-19T10:00:00+00:00",
    }
    steps = [
        {
            "checkpoint_id": "c1",
            "step": 1,
            "next_node": "escalation",
            "ts": "2026-12-19T10:00:00+00:00",
            "state_diff": {"red_flags": ["chest_pain_radiating"]},
        }
    ]
    at = page("history", "clinician", FakeClient(task=task, history=steps))
    at.text_input(key="history_thread").set_value("t-1").run()
    assert [m.name for m in at.chat_message] == ["user"]
    assert any("escalation" in e.label for e in at.expander)
    assert "chest pain radiating" in texts(at.error)


def test_history_unknown_thread():
    at = page("history", "clinician", FakeClient())
    at.text_input(key="history_thread").set_value("nope").run()
    assert "No conversation" in texts(at.info)


def test_app_entry_point_runs_with_navigation():
    at = AppTest.from_file("../../frontend/streamlit_app.py", default_timeout=10)
    at.session_state["client:patient"] = FakeClient()
    at.run()
    assert not at.exception and at.title[0].value == "Symptom check"


def test_one_malformed_card_does_not_break_the_queue():
    broken = ESI_CARD | {"approval_id": "ap_bad", "proposal": {"esi_level": 4}}  # no rationale
    at = page("clinician", "clinician", FakeClient(cards=[broken, EMERGENCY_CARD]))
    assert not at.exception
    assert "couldn't be displayed" in texts(at.warning)
    assert at.button(key="FormSubmitter:form_ap_em-Acknowledge")  # later cards still render


def test_long_queue_can_show_more():
    cards = [ESI_CARD | {"approval_id": f"ap_{i}"} for i in range(51)]
    at = page("clinician", "clinician", FakeClient(cards=cards))
    assert "50+ waiting" in texts(at.caption)
    at.button(key="more").click().run()
    assert "51 waiting" in texts(at.caption)
