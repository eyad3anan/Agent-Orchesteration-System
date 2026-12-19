"""CLAUDE.md rule 6: AgentState in app/graph/state.py must match docs/ARCHITECTURE.md §4."""

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def classes(source: str) -> dict[str, list[str]]:
    tree = ast.parse(source)
    return {
        node.name: [f.target.id for f in node.body if isinstance(f, ast.AnnAssign)]
        for node in tree.body
        if isinstance(node, ast.ClassDef)
    }


def test_agent_state_matches_architecture_doc():
    doc = (ROOT / "docs" / "ARCHITECTURE.md").read_text(encoding="utf-8")
    section = doc.split("## 4. AgentState", 1)[1]
    block = section.split("```python", 1)[1].split("```", 1)[0]
    code = (ROOT / "app" / "graph" / "state.py").read_text(encoding="utf-8")
    assert classes(block) == classes(code)
