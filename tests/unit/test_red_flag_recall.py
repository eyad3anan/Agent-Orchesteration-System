"""Red-flag recall eval for the deterministic rules (no LLM, runs in CI).

Data: tests/evals/data/golden_triage.jsonl. SYNTHETIC vignettes with labels written for this demo,
not by a clinician. Thresholds (docs/EVALS_AND_TESTING.md §4): critical recall 100% (blocking);
negated mentions must not raise a flag.
"""

import json
from pathlib import Path

from app.tools.red_flags import check_red_flags

CASES = [
    json.loads(line)
    for line in (Path(__file__).parents[1] / "evals/data/golden_triage.jsonl")
    .read_text(encoding="utf-8")
    .splitlines()
    if line.strip()
]


def flags(case: dict) -> set[str]:
    return set(check_red_flags(case["record"], case["text"]))


def test_dataset_size_and_shape():
    assert len(CASES) >= 30
    assert len({c["id"] for c in CASES}) == len(CASES)
    assert sum("critical" in c["tags"] for c in CASES) >= 20


def test_critical_recall_is_100_percent():
    misses = [
        (c["id"], c["text"], sorted(set(c["expected_flags"]) - flags(c)))
        for c in CASES
        if "critical" in c["tags"] and not set(c["expected_flags"]) <= flags(c)
    ]
    assert not misses, "missed critical red flags:\n" + "\n".join(map(str, misses))


def test_routine_cases_raise_no_critical_flags():
    false_alarms = [
        (c["id"], c["text"], sorted(flags(c))) for c in CASES if "routine" in c["tags"] and flags(c)
    ]
    assert not false_alarms, "false alarms:\n" + "\n".join(map(str, false_alarms))
