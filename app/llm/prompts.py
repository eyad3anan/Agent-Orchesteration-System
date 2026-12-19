"""Versioned prompts live in app/prompts/{agent}.v{N}.md (docs/PROMPTS.md). Never edit a released version."""

import string
from functools import lru_cache
from pathlib import Path

from app.config import get_settings

PROMPTS_DIR = Path(__file__).resolve().parents[1] / "prompts"


@lru_cache
def load_prompt(agent: str, version: int | None = None) -> str:
    v = version or get_settings().PROMPT_VERSIONS.get(agent, 1)
    path = PROMPTS_DIR / f"{agent}.v{v}.md"
    if not path.exists():
        raise FileNotFoundError(f"prompt {agent} v{v} not found at {path}")
    return path.read_text(encoding="utf-8").strip()


def load_template(template_id: str) -> str:
    return (PROMPTS_DIR / "templates" / f"{template_id}.md").read_text(encoding="utf-8").strip()


def render(template: str, **values: object) -> str:
    """str.format, but missing AND unexpected variables are errors (prompt/code drift)."""
    expected = {name for _, name, _, _ in string.Formatter().parse(template) if name}
    if missing := expected - values.keys():
        raise KeyError(f"prompt variables missing: {sorted(missing)}")
    if extra := values.keys() - expected:
        raise KeyError(f"unexpected prompt variables: {sorted(extra)}")
    return template.format(**values)
