from app.memory.vector_store import chunk_id, chunk_text, parse_doc_metadata, split_sections

DOC = """<!-- specialty: cardiology; doc_version: 2026-12 -->
# Title

Intro paragraph.

## Red flags
- a
- b

## Table
| a | b |
|---|---|
| 1 | 2 |
"""


def test_parse_doc_metadata():
    assert parse_doc_metadata(DOC) == {"specialty": "cardiology", "doc_version": "2026-12"}
    assert parse_doc_metadata("# no meta") == {}


def test_split_sections_by_heading():
    body = DOC.split("-->", 1)[1]  # ingest strips the meta comment before splitting
    titles = [t for t, _ in split_sections(body)]
    assert titles == ["Title", "Red flags", "Table"]
    assert split_sections("") == []
    assert split_sections("plain text") == [("", "plain text")]


def test_chunks_respect_max_and_keep_blocks_whole():
    blocks = [f"para {i} " + "x" * 90 for i in range(20)]  # ~100 chars each
    chunks = chunk_text("\n\n".join(blocks), max_chars=350, overlap=120)
    assert all(len(c) <= 350 for c in chunks)
    for block in blocks:  # every block appears intact somewhere
        assert any(block in c for c in chunks)


def test_overlap_carries_last_block():
    blocks = [f"b{i}" + "y" * 98 for i in range(6)]
    chunks = chunk_text("\n\n".join(blocks), max_chars=250, overlap=120)
    assert chunks[1].startswith(chunks[0].split("\n\n")[-1])


def test_table_not_split():
    table = "| a | b |\n|---|---|\n" + "\n".join(f"| {i} | {i} |" for i in range(10))
    chunks = chunk_text("intro\n\n" + table + "\n\noutro", max_chars=len(table) + 10, overlap=0)
    assert any(table in c for c in chunks)


def test_oversized_block_hard_split_with_overlap():
    chunks = chunk_text("z" * 1000, max_chars=400, overlap=100)
    assert all(len(c) <= 400 for c in chunks)
    assert sum(len(c) for c in chunks) >= 1000


def test_chunk_id_deterministic():
    assert chunk_id("a.md", "0:S", 1) == chunk_id("a.md", "0:S", 1)
    assert chunk_id("a.md", "0:S", 1) != chunk_id("a.md", "1:S", 1)
    assert chunk_id("a.md", "0:S", 1).startswith("g_")
