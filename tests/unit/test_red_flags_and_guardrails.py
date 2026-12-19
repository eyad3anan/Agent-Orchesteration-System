import pytest

from app.safety.guardrails import check_patient_output
from app.tools.red_flags import check_red_flags, critical_flag_ids, is_critical


@pytest.mark.parametrize(
    "text,flag",
    [
        ("crushing chest pain and short of breath", "chest_pain_with_dyspnea"),
        ("chest pressure, I'm all sweaty", "chest_pain_with_diaphoresis"),
        ("chest tightness going down my arm", "chest_pain_radiating"),
        ("my face is drooping and speech is slurred", "stroke_signs"),
        ("worst headache of my life", "thunderclap_headache"),
        ("I can't breathe", "severe_breathing_difficulty"),
        ("my throat is swelling after peanuts", "anaphylaxis_airway"),
        ("hives everywhere and wheezing", "anaphylaxis_hives_breathing"),
        ("I keep thinking about suicide", "self_harm"),
        ("I want to hurt someone", "harm_to_others"),
        ("the bleeding won't stop", "uncontrolled_bleeding"),
        ("I passed out at work", "loss_of_consciousness"),
        ("he had a seizure", "new_seizure"),
        ("I'm pregnant and bleeding", "pregnancy_bleeding_or_severe_pain"),
    ],
)
def test_keyword_rules(text, flag):
    assert flag in check_red_flags({}, text)


@pytest.mark.parametrize(
    "vitals,flag",
    [
        ({"spo2": 91}, "spo2_below_92"),
        ({"hr": 131}, "heart_rate_above_130"),
        ({"hr": 39}, "heart_rate_below_40"),
        ({"sbp": 89}, "systolic_bp_below_90"),
        ({"temp_c": 40.0}, "temperature_40_or_above"),
        ({"rr": 31}, "resp_rate_above_30"),
    ],
)
def test_vital_thresholds_fire(vitals, flag):
    assert flag in check_red_flags({"vitals": vitals})


@pytest.mark.parametrize(
    "vitals", [{"spo2": 92}, {"hr": 130}, {"hr": 40}, {"sbp": 90}, {"temp_c": 39.9}, {"rr": 30}]
)
def test_vital_boundaries_do_not_fire(vitals):
    assert check_red_flags({"vitals": vitals}) == []


@pytest.mark.parametrize(
    "text",
    [
        "no chest pain, just short of breath when running",
        "denies any seizure",
        "mild headache for two days",
        "not pregnant, some bleeding from a cut on my finger",
    ],
)
def test_negated_or_benign_text_does_not_fire(text):
    assert check_red_flags({}, text) == []


def test_infant_fever_needs_age_and_fever():
    assert "infant_fever" in check_red_flags({"age_years": 0.2}, "baby has a fever")
    assert "infant_fever" in check_red_flags({"age_years": 0.1, "vitals": {"temp_c": 38.2}})
    assert "infant_fever" not in check_red_flags({"age_years": 0.5}, "baby has a fever")
    assert "infant_fever" not in check_red_flags({"age_years": 0.2}, "baby is fussy")


def test_record_fields_are_checked_not_only_raw_text():
    rec = {"chief_complaint": "chest pain", "symptoms": ["diaphoresis"]}
    assert "chest_pain_with_diaphoresis" in check_red_flags(rec)


def test_only_rule_flags_are_critical():
    assert is_critical("self_harm") and is_critical("infant_fever")
    assert not is_critical("llm:possible_migraine")
    assert len(critical_flag_ids()) >= 20


@pytest.mark.parametrize(
    "text",
    [
        "You have a migraine.",
        "You've got the flu",
        "Take 400 mg of ibuprofen",
        "take two tablets of paracetamol",
        "Don't worry, it's nothing serious",
        "You're fine, no need to see a doctor",
        "Thanks for sharing. You have pneumonia.",
        "Do you have a cough? You probably have the flu.",
    ],
)
def test_guardrail_blocks(text):
    assert check_patient_output(text)[0] is False


@pytest.mark.parametrize(
    "text",
    [
        "How long have you had the headache?",
        "On a scale of 0 to 10, how bad is the pain?",
        "Guidelines list sudden severe headache as a warning sign [g_1].",
        "Please seek emergency care now.",
        "Do you have a fever?",
        "Thanks. Do you have any other symptoms, like nausea?",
        "You have been very clear, thank you. How long has it lasted?",
        "It sounds like you have had this for two days.",
    ],
)
def test_guardrail_allows(text):
    assert check_patient_output(text) == (True, None)
