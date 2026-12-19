import re
from pathlib import Path

import pytest

from app.llm.clients import ROUTES
from app.llm.prompts import load_prompt, load_template, render

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("agent", list(ROUTES))
def test_every_routed_agent_has_a_v1_prompt(agent):
    assert len(load_prompt(agent, 1)) > 50


def test_missing_version_raises():
    with pytest.raises(FileNotFoundError):
        load_prompt("supervisor", 99)


def test_render_strict_about_variables():
    assert render("hi {name}", name="x") == "hi x"
    with pytest.raises(KeyError, match="missing"):
        render("hi {name}")
    with pytest.raises(KeyError, match="unexpected"):
        render("hi {name}", name="x", other=1)


def test_supervisor_prompt_renders():
    assert "STATE" in render(load_prompt("supervisor"), state_summary="STATE")


def test_templates_exist():
    assert "emergency" in load_template("emergency_now").lower()
    assert "{crisis_line}" in load_template("crisis_line")


def test_llm_sdks_only_imported_in_app_llm():
    """CLAUDE.md rule 3: every LLM call goes through app/llm (redaction + fallback)."""
    pattern = re.compile(
        r"^\s*(from\s+google(\.genai|\s+import\s+genai)|import\s+google\.genai|from\s+groq|import\s+groq)\b",
        re.M,
    )
    offenders = [
        str(p.relative_to(ROOT))
        for folder in ("app", "frontend")
        for p in (ROOT / folder).rglob("*.py")
        if "llm" not in p.relative_to(ROOT).parts and pattern.search(p.read_text(encoding="utf-8"))
    ]
    assert offenders == []


def test_api_process_does_not_load_the_graph_or_llm_stack():
    """CLAUDE.md rule 5: the graph never runs in the FastAPI process."""
    import subprocess
    import sys

    code = (
        "import sys, app.api.main; "
        "bad = [m for m in ('app.graph.builder', 'app.workers.tasks', 'app.workers.runner', "
        "'app.llm.clients', 'presidio_analyzer') if m in sys.modules]; print(bad)"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "[]"
