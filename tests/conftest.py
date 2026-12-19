import os
from pathlib import Path

# Unit tests must run without a real .env (e.g. in CI). Env vars beat .env in pydantic-settings,
# so only set placeholders when there is no .env, or they would shadow real keys in evals.
if not (Path(__file__).resolve().parents[1] / ".env").exists():
    os.environ.setdefault("GEMINI_API_KEY", "test-gemini")
    os.environ.setdefault("GROQ_API_KEY", "test-groq")
