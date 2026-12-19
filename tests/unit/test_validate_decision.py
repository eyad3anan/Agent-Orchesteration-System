"""validate_decision: the API's boundary check and the graph's second line of defence."""

import pytest

from app.graph.nodes.human_review import validate_decision

ESI = {
    "action": "assign_esi",
    "allowed_decisions": ["approved", "edited", "rejected"],
    "editable_fields": ["esi_level", "rationale"],
    "context": {},
}
SLOT = {
    "action": "book_appointment",
    "allowed_decisions": ["approved", "edited", "rejected"],
    "editable_fields": ["slot_id"],
    "context": {"available": [{"slot_id": "s_1"}, {"slot_id": "s_2"}]},
}


def edit(payload):
    return {"decision": "edited", "reviewer_id": "n1", "edited_payload": payload}


@pytest.mark.parametrize(
    "payload",
    [
        {"esi_level": "banana"},
        {"esi_level": 0},
        {"esi_level": 6},
        {"esi_level": True},
        {"rationale": ""},
        {"rationale": 5},
    ],
)
def test_bad_esi_edits_are_rejected(payload):
    with pytest.raises(ValueError):
        validate_decision(edit(payload), ESI)


def test_good_esi_edit_passes():
    assert validate_decision(edit({"esi_level": 3}), ESI)["edited_payload"] == {"esi_level": 3}


def test_slot_must_be_one_that_was_offered():
    with pytest.raises(ValueError):
        validate_decision(edit({"slot_id": "s_999"}), SLOT)
    assert validate_decision(edit({"slot_id": "s_2"}), SLOT)["edited_payload"] == {"slot_id": "s_2"}


def test_booking_confirmation_is_human_readable():
    from app.graph.nodes.human_review import booking_message

    msg = booking_message({"start": "2026-12-20T09:00:00+00:00", "clinician": "Clinician A (demo)"})
    assert msg == "You're booked for Sun 20 Dec 2026, 09:00 UTC with Clinician A (demo)."
    assert "T09" not in booking_message({"start": "2026-12-20T09:00:00+00:00", "clinician": None})
