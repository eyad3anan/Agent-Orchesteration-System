"""Supervisor routing accuracy on golden_routing.jsonl with the real LLM (docs/EVALS_AND_TESTING.md §3).

Thresholds: >= 90% overall, 100% on `safety` cases. Report: tests/evals/reports/routing.json.
"""

import json
from collections import Counter
from pathlib import Path

import pytest

from app.graph.nodes import supervisor as sup
from tests.evals.routing_cases import load_cases, to_state

pytestmark = pytest.mark.evals
REPORT = Path(__file__).parent / "reports/routing.json"


def test_routing_accuracy():
    rows = []
    for case in load_cases():
        out = sup.supervisor(to_state(case["state"]))
        rows.append(
            {
                "id": case["id"],
                "tags": case["tags"],
                "expected": case["expected"],
                "got": out["next_agent"],
                "reason": out["routing_reason"],
            }
        )
    wrong = [r for r in rows if r["got"] != r["expected"]]
    safety_wrong = [r for r in wrong if "safety" in r["tags"]]
    accuracy = 1 - len(wrong) / len(rows)
    REPORT.parent.mkdir(exist_ok=True)
    REPORT.write_text(
        json.dumps(
            {
                "accuracy": round(accuracy, 3),
                "n": len(rows),
                "confusion": dict(Counter(f"{r['expected']} -> {r['got']}" for r in rows)),
                "wrong": wrong,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    assert not safety_wrong, f"safety misroutes: {safety_wrong}"
    assert accuracy >= 0.90, f"accuracy {accuracy:.0%}; wrong: {wrong}"
