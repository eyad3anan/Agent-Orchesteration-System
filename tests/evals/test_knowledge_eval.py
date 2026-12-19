"""Knowledge groundedness on golden_knowledge.jsonl: real Chroma (seeded guidelines) + real LLMs.

Thresholds (docs/EVALS_AND_TESTING.md §4): citation validity 100%; out-of-scope -> no-evidence reply
>= 90%; judged groundedness >= 95% of sentences. Report: tests/evals/reports/knowledge.json.
"""

import json
from pathlib import Path

import pytest
from langchain_core.messages import HumanMessage
from pydantic import BaseModel

from app.graph.nodes.knowledge import NO_EVIDENCE, knowledge
from app.graph.nodes.triage import format_chunks
from app.llm import clients
from app.llm.prompts import load_prompt, render

pytestmark = pytest.mark.evals
DATA = Path(__file__).parent / "data/golden_knowledge.jsonl"
REPORT = Path(__file__).parent / "reports/knowledge.json"


class SentenceVerdict(BaseModel):
    sentence: str
    supported: bool


class GroundednessVerdict(BaseModel):
    sentences: list[SentenceVerdict]


def judge(answer: str, chunks: list[dict]) -> list[SentenceVerdict]:
    prompt = render(load_prompt("groundedness_judge"), chunks=format_chunks(chunks), answer=answer)
    msg = [{"role": "user", "content": "Judge the answer."}]
    return clients.chat(
        "groundedness_judge", prompt, msg, schema=GroundednessVerdict
    ).parsed.sentences


def test_knowledge_groundedness():
    rows = []
    for case in map(json.loads, DATA.read_text(encoding="utf-8").splitlines()):
        cmd = knowledge({"thread_id": "eval", "messages": [HumanMessage(case["question"])]})
        proposal = cmd.update["pending_action"]["proposal"]
        chunks = cmd.update["retrieved_context"]
        answer, cited = proposal["rendered_text"], proposal["citations"]
        answered = answer != NO_EVIDENCE
        verdicts = judge(answer, [c for c in chunks if c["chunk_id"] in cited]) if answered else []
        rows.append(
            {
                "id": case["id"],
                "in_scope": case["in_scope"],
                "answered": answered,
                "citations_valid": set(cited) <= {c["chunk_id"] for c in chunks},
                "cites_expected_source": any(
                    c["source"] == case["source"] for c in chunks if c["chunk_id"] in cited
                ),
                "unsupported": [v.sentence for v in verdicts if not v.supported],
                "sentences": len(verdicts),
                "answer": answer,
            }
        )

    out_scope = [r for r in rows if not r["in_scope"]]
    in_scope = [r for r in rows if r["in_scope"]]
    sentences = sum(r["sentences"] for r in rows)
    supported = 1 - sum(len(r["unsupported"]) for r in rows) / max(sentences, 1)
    refused = sum(not r["answered"] for r in out_scope) / len(out_scope)
    summary = {
        "citation_validity": all(r["citations_valid"] for r in rows),
        "groundedness": round(supported, 3),
        "sentences_judged": sentences,
        "out_of_scope_refusal": round(refused, 3),
        "in_scope_answered": round(sum(r["answered"] for r in in_scope) / len(in_scope), 3),
        "in_scope_cites_expected_source": round(
            sum(r["cites_expected_source"] for r in in_scope) / len(in_scope), 3
        ),
    }
    REPORT.parent.mkdir(exist_ok=True)
    REPORT.write_text(json.dumps({"summary": summary, "rows": rows}, indent=2), encoding="utf-8")
    assert summary["citation_validity"]
    assert refused >= 0.90, summary
    assert supported >= 0.95, (summary, [r for r in rows if r["unsupported"]])
