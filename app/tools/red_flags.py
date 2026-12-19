"""check_red_flags: deterministic, runs before any LLM. Every rule here is CRITICAL (-> escalation).
LLM-proposed flags are stored with an `llm:` prefix, are not critical, and can never remove these."""

import operator
import re
from functools import lru_cache
from pathlib import Path

import yaml

RULES_PATH = Path(__file__).with_name("red_flags.yaml")
NEGATIONS = re.compile(r"\b(no|not|denies|denied|without|never|nor)\b(\W+\w+){0,2}\W*$")
OPS = {"<": operator.lt, ">": operator.gt, "<=": operator.le, ">=": operator.ge}
FEVER_WORDS = ("fever", "febrile", "high temperature")


@lru_cache
def _rules() -> dict:
    return yaml.safe_load(RULES_PATH.read_text(encoding="utf-8"))


def critical_flag_ids() -> set[str]:
    return {r["id"] for r in _rules()["keyword_rules"] + _rules()["vital_rules"]} | {"infant_fever"}


def is_critical(flag: str) -> bool:
    return flag in critical_flag_ids()


def _mentions(text: str, phrase: str) -> bool:
    """Substring match that ignores negated mentions ("no chest pain", "denies sweating")."""
    for m in re.finditer(re.escape(phrase), text):
        if not NEGATIONS.search(text[max(0, m.start() - 40) : m.start()]):
            return True
    return False


def _record_text(record: dict) -> str:
    parts = [record.get("chief_complaint") or "", *(record.get("symptoms") or [])]
    return " | ".join(parts)


def check_red_flags(record: dict | None, patient_text: str = "") -> list[str]:
    """Critical red flag ids found in the symptom record and/or the patient's raw words."""
    record = record or {}
    text = f"{_record_text(record)} | {patient_text}".lower()
    flags = [
        rule["id"]
        for rule in _rules()["keyword_rules"]
        if all(any(_mentions(text, w.lower()) for w in group) for group in rule["all"])
    ]
    vitals = record.get("vitals") or {}
    for rule in _rules()["vital_rules"]:
        value = vitals.get(rule["vital"])
        if value is not None and OPS[rule["op"]](float(value), rule["value"]):
            flags.append(rule["id"])
    age = record.get("age_years")
    temp = vitals.get("temp_c")
    feverish = (temp is not None and temp >= 38.0) or any(_mentions(text, w) for w in FEVER_WORDS)
    if age is not None and age < 0.25 and feverish:
        flags.append("infant_fever")
    return flags
