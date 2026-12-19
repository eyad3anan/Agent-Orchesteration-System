import os
from pathlib import Path

import pytest

# Unit tests must run without a real .env (e.g. in CI). Env vars beat .env in pydantic-settings,
# so only set placeholders when there is no .env, or they would shadow real keys in evals.
if not (Path(__file__).resolve().parents[1] / ".env").exists():
    os.environ.setdefault("GEMINI_API_KEY", "test-gemini")
    os.environ.setdefault("GROQ_API_KEY", "test-groq")

# Tests never touch the demo data: their own Postgres database and Redis DB 1, on the same servers.
# Set before anything calls get_settings(); worker subprocesses started by evals inherit it.
TEST_DB = "careflow_test"
if "CAREFLOW_TEST_ISOLATED" not in os.environ:
    from app.config import Settings

    _s = Settings()
    os.environ["CAREFLOW_MAIN_DATABASE_URL"] = _s.DATABASE_URL
    os.environ["DATABASE_URL"] = _s.DATABASE_URL.rsplit("/", 1)[0] + "/" + TEST_DB
    os.environ["REDIS_URL"] = _s.REDIS_URL.rsplit("/", 1)[0] + "/1"
    os.environ["CAREFLOW_TEST_ISOLATED"] = "1"


def prepare_test_database() -> None:
    """Create careflow_test if missing, migrate it, create the checkpoint tables, seed demo slots."""
    import psycopg
    from alembic.config import Config

    from alembic import command

    with psycopg.connect(os.environ["CAREFLOW_MAIN_DATABASE_URL"], autocommit=True) as admin:
        if not admin.execute("SELECT 1 FROM pg_database WHERE datname = %s", (TEST_DB,)).fetchone():
            admin.execute(f'CREATE DATABASE "{TEST_DB}"')
    root = Path(__file__).resolve().parents[1]
    cfg = Config(str(root / "alembic.ini"))
    cfg.set_main_option("script_location", str(root / "alembic"))
    command.upgrade(cfg, "head")
    from app.memory import seed_slots
    from app.memory.checkpointer import get_checkpointer

    get_checkpointer().setup()
    seed_slots.main()


@pytest.fixture
def tools(monkeypatch):
    """Stub every tool that would hit Chroma/Gemini or the clinic tables; records side effects."""
    from app.tools import clinical
    from app.tools import scheduling as sched
    from tests.fakes import CHUNKS, SLOTS

    calls = {"book": [], "send": [], "summary": []}
    monkeypatch.setattr(clinical, "lookup_guideline", lambda q, k=5, where=None: CHUNKS)
    monkeypatch.setattr(clinical, "recall_patient_history", lambda pid: None)
    monkeypatch.setattr(clinical, "patient_names", lambda pid: [])
    monkeypatch.setattr(clinical, "save_patient_summary", lambda *a: calls["summary"].append(a))
    monkeypatch.setattr(sched, "find_available_slots", lambda esi: SLOTS)
    monkeypatch.setattr(sched, "book_appointment", lambda *a, **kw: calls["book"].append((a, kw)))
    monkeypatch.setattr(sched, "send_patient_message", lambda *a: calls["send"].append(a))
    return calls
