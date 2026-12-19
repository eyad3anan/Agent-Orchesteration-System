"""Ingest data/guidelines/*.md into ChromaDB. Run: `uv run python -m app.memory.seed_knowledge`.

Needs GEMINI_API_KEY in .env (embeddings). Re-running is safe: chunks are upserted by id.
"""

from pathlib import Path

from app.memory.vector_store import ingest_guideline

GUIDELINES_DIR = Path(__file__).resolve().parents[2] / "data" / "guidelines"


def main() -> None:
    files = sorted(GUIDELINES_DIR.glob("*.md"))
    if not files:
        raise SystemExit(f"No guideline files in {GUIDELINES_DIR}")
    for path in files:
        n = ingest_guideline(path.read_text(encoding="utf-8"), source=path.name)
        print(f"{path.name}: {n} chunks")


if __name__ == "__main__":
    main()
