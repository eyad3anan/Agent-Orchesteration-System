import pytest

from app.safety.redaction import Redactor


@pytest.mark.parametrize(
    "text,secret",
    [
        ("email me at jane.doe@example.com please", "jane.doe@example.com"),
        ("call 555-123-4567 tonight", "555-123-4567"),
        ("my number is +1 (415) 555 0199", "555 0199"),
        ("SSN 123-45-6789", "123-45-6789"),
        ("MRN: 00482913", "00482913"),
        ("patient pt_8f3a2 again", "pt_8f3a2"),
        ("born 1980-04-12", "1980-04-12"),
        ("DOB 04/12/1980", "04/12/1980"),
        ("born March 3, 1975", "March 3, 1975"),
        ("born 3rd March 1975", "3rd March 1975"),
        ("I live at 42 Baker Street", "42 Baker Street"),
        ("zip 94110", "94110"),
    ],
)
def test_regex_identifiers_redacted(text, secret):
    out = Redactor(use_ner=False).redact(text)
    assert secret not in out
    assert "[" in out


@pytest.mark.parametrize(
    "text",
    [
        "45 year old male with chest pain for 2 days",
        "BP 120/80, HR 112, SpO2 93%, temp 38.9 C, RR 24",
        "taking ibuprofen 400mg twice daily, allergic to penicillin",
        "pain 8/10 started yesterday, worse since 3 hours ago",
        "glucose 5.6 mmol/L, weight 82 kg",
    ],
)
def test_clinical_facts_kept(text):
    assert Redactor(use_ner=False).redact(text) == text


def test_known_names_full_and_parts_case_insensitive():
    r = Redactor(known_names=["Jane Doe"], use_ner=False)
    out = r.redact("Jane Doe says jane is tired; Ms DOE agrees")
    assert "Jane" not in out and "jane" not in out and "DOE" not in out


def test_same_value_same_token_and_restore():
    r = Redactor(use_ner=False)
    a = r.redact("call 555-123-4567")
    b = r.redact("again 555-123-4567 or 555-987-6543")
    assert a.split()[-1] == b.split()[1]
    assert b.split()[1] != b.split()[-1]
    assert r.restore(b) == "again 555-123-4567 or 555-987-6543"


def test_restore_ignores_unknown_tokens():
    r = Redactor(use_ner=False)
    r.redact("x 555-123-4567")
    assert r.restore("[PERSON_9] and [PHONE_1]") == "[PERSON_9] and 555-123-4567"


def test_ner_catches_unknown_person_and_place():
    out = Redactor().redact("My neighbour Robert Johnson drove me from Chicago. Chest pain 7/10.")
    assert "Robert" not in out and "Johnson" not in out and "Chicago" not in out
    assert "Chest pain 7/10" in out


@pytest.mark.parametrize(
    "text", ["Answer as JSON.", "Produce the triage proposal as JSON.", "Choose a slot as JSON."]
)
def test_node_instructions_are_not_mistaken_for_names(text):
    # spaCy tagged "JSON" as a PERSON, so the model was told "Answer as [PERSON_1]."
    assert Redactor().redact(text) == text
