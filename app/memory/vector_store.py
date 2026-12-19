"""Long-term memory in ChromaDB (docs/MEMORY_SCHEMA.md §3).

We compute embeddings ourselves (Gemini) and pass vectors to Chroma, so write and query
always use the same model and task types, and tests can inject a fake embedder.
"""

import hashlib
import re
import time
from collections.abc import Callable
from functools import lru_cache

import chromadb
from chromadb.api import ClientAPI
from chromadb.api.models.Collection import Collection

from app.config import get_settings

GUIDELINES = "clinical_guidelines"
PATIENT_MEMORY = "patient_memory"

# shortcut: ~4 chars per token instead of a real tokenizer; swap in one if chunk sizes matter more
MAX_CHUNK_CHARS = 800 * 4
OVERLAP_CHARS = 100 * 4
EMBED_BATCH = 100

# (texts, task_type) -> vectors. task_type: RETRIEVAL_DOCUMENT | RETRIEVAL_QUERY
Embedder = Callable[[list[str], str], list[list[float]]]


# ---------- embeddings ----------


def gemini_embedder(texts: list[str], task_type: str) -> list[list[float]]:
    # Imported here so the rest of the module works without the SDK configured (tests, tooling).
    # Phase 3 moves this behind app/llm/clients.py (redaction + rate limiting).
    from google import genai
    from google.genai import types

    s = get_settings()
    client = genai.Client(api_key=s.GEMINI_API_KEY.get_secret_value())
    vectors: list[list[float]] = []
    for i in range(0, len(texts), EMBED_BATCH):
        resp = client.models.embed_content(
            model=s.GEMINI_EMBEDDING_MODEL,
            contents=texts[i : i + EMBED_BATCH],
            config=types.EmbedContentConfig(task_type=task_type),
        )
        vectors.extend(e.values for e in resp.embeddings)
    return vectors


# ---------- client / collections ----------


@lru_cache
def get_client() -> ClientAPI:
    s = get_settings()
    return chromadb.HttpClient(host=s.CHROMA_HOST, port=s.CHROMA_PORT)


def get_collection(name: str, client: ClientAPI | None = None) -> Collection:
    return (client or get_client()).get_or_create_collection(
        name, configuration={"hnsw": {"space": "cosine"}}, embedding_function=None
    )


# ---------- chunking ----------

_HEADING = re.compile(r"^(#{1,6})\s+(.*)$", re.MULTILINE)


def split_sections(markdown: str) -> list[tuple[str, str]]:
    """[(section_title, body)] split on markdown headings. Text before the first heading -> ''."""
    matches = list(_HEADING.finditer(markdown))
    if not matches:
        return [("", markdown.strip())] if markdown.strip() else []
    sections = []
    if pre := markdown[: matches[0].start()].strip():
        sections.append(("", pre))
    for m, nxt in zip(matches, matches[1:] + [None], strict=True):
        body = markdown[m.end() : nxt.start() if nxt else len(markdown)].strip()
        if body:
            sections.append((m.group(2).strip(), body))
    return sections


def chunk_text(
    text: str, max_chars: int = MAX_CHUNK_CHARS, overlap: int = OVERLAP_CHARS
) -> list[str]:
    """Pack whole paragraphs (blank-line separated blocks) into chunks, so tables and list items
    are never cut. Only a single block longer than max_chars is hard-split, with overlap."""
    blocks = [b.strip() for b in re.split(r"\n\s*\n", text) if b.strip()]
    chunks: list[str] = []
    current: list[str] = []

    def size(parts: list[str]) -> int:
        return sum(len(p) for p in parts) + 2 * max(len(parts) - 1, 0)

    for block in blocks:
        if len(block) > max_chars:
            if current:
                chunks.append("\n\n".join(current))
                current = []
            step = max_chars - overlap
            chunks.extend(block[i : i + max_chars] for i in range(0, len(block), step))
            continue
        if current and size(current + [block]) > max_chars:
            chunks.append("\n\n".join(current))
            # carry the last block over as overlap when it is short enough
            current = [current[-1]] if len(current[-1]) <= overlap else []
            if size(current + [block]) > max_chars:
                current = []
        current.append(block)
    if current:
        chunks.append("\n\n".join(current))
    return chunks


def chunk_id(source: str, section: str, index: int) -> str:
    return "g_" + hashlib.sha1(f"{source}|{section}|{index}".encode()).hexdigest()[:8]


_META = re.compile(r"<!--\s*(.*?)\s*-->", re.DOTALL)


def parse_doc_metadata(markdown: str) -> dict[str, str]:
    """Reads a leading `<!-- specialty: cardiology; doc_version: 2026-12 -->` comment."""
    m = _META.match(markdown.lstrip())
    if not m:
        return {}
    pairs = (p.split(":", 1) for p in m.group(1).split(";") if ":" in p)
    return {k.strip(): v.strip() for k, v in pairs}


# ---------- clinical_guidelines ----------


def ingest_guideline(
    markdown: str,
    source: str,
    embedder: Embedder = gemini_embedder,
    collection: Collection | None = None,
) -> int:
    """Upsert a guideline doc; drop chunks from older versions of the same source. Returns #chunks."""
    col = collection or get_collection(GUIDELINES)
    meta = parse_doc_metadata(markdown)
    specialty = meta.get("specialty", "general")
    doc_version = meta.get("doc_version", "unversioned")
    body = _META.sub("", markdown, count=1) if meta else markdown

    ids, docs, metas = [], [], []
    for s_idx, (section, text) in enumerate(split_sections(body)):
        for i, chunk in enumerate(chunk_text(text)):
            # section index in the key: two sections with the same heading must not collide
            ids.append(chunk_id(source, f"{s_idx}:{section}", i))
            docs.append(f"{section}\n\n{chunk}" if section else chunk)
            metas.append(
                {
                    "source": source,
                    "section": section,
                    "specialty": specialty,
                    "doc_version": doc_version,
                    "chunk_index": i,
                    "ingested_at": int(time.time()),
                    "kind": "guideline",
                }
            )
    if not ids:
        return 0
    col.upsert(
        ids=ids, documents=docs, metadatas=metas, embeddings=embedder(docs, "RETRIEVAL_DOCUMENT")
    )
    col.delete(where={"$and": [{"source": source}, {"doc_version": {"$ne": doc_version}}]})
    return len(ids)


def query_guidelines(
    query: str,
    k: int = 5,
    where: dict | None = None,
    embedder: Embedder = gemini_embedder,
    collection: Collection | None = None,
    max_distance: float | None = None,
) -> list[dict]:
    """Top-k chunks as {chunk_id, text, source, section, score}; far results dropped."""
    col = collection or get_collection(GUIDELINES)
    limit = get_settings().RETRIEVAL_MAX_DISTANCE if max_distance is None else max_distance
    res = col.query(
        query_embeddings=embedder([query], "RETRIEVAL_QUERY"),
        n_results=k,
        where=where,
        include=["documents", "metadatas", "distances"],
    )
    out = []
    for cid, doc, meta, dist in zip(
        res["ids"][0], res["documents"][0], res["metadatas"][0], res["distances"][0], strict=True
    ):
        if dist <= limit:
            out.append(
                {
                    "chunk_id": cid,
                    "text": doc,
                    "source": meta["source"],
                    "section": meta["section"],
                    "score": 1 - dist,
                }
            )
    return out


# ---------- patient_memory ----------


def save_patient_summary(
    patient_id: str,
    thread_id: str,
    summary: str,
    esi_level: int | None = None,
    embedder: Embedder = gemini_embedder,
    collection: Collection | None = None,
    now: int | None = None,
) -> str:
    """Store a REDACTED visit summary. Caller must redact first (no names/DOB/contacts)."""
    col = collection or get_collection(PATIENT_MEMORY)
    now = now or int(time.time())
    ttl = get_settings().PATIENT_MEMORY_TTL_DAYS * 86_400
    doc_id = f"pm_{thread_id}"
    meta = {
        "patient_id": patient_id,
        "thread_id": thread_id,
        "kind": "visit_summary",
        "created_at": now,
        "expires_at": now + ttl,
    }
    if esi_level is not None:
        meta["esi_level"] = esi_level
    col.upsert(
        ids=[doc_id],
        documents=[summary],
        metadatas=[meta],
        embeddings=embedder([summary], "RETRIEVAL_DOCUMENT"),
    )
    return doc_id


def recall_patient_history(
    patient_id: str, collection: Collection | None = None, now: int | None = None
) -> list[dict]:
    """Non-expired summaries for a patient, newest first. Metadata filter only, no embedding call."""
    col = collection or get_collection(PATIENT_MEMORY)
    now = now or int(time.time())
    res = col.get(
        where={"$and": [{"patient_id": patient_id}, {"expires_at": {"$gt": now}}]},
        include=["documents", "metadatas"],
    )
    rows = [
        {"id": i, "summary": d, **m}
        for i, d, m in zip(res["ids"], res["documents"], res["metadatas"], strict=True)
    ]
    return sorted(rows, key=lambda r: r["created_at"], reverse=True)


def purge_expired_memory(collection: Collection | None = None, now: int | None = None) -> int:
    col = collection or get_collection(PATIENT_MEMORY)
    now = now or int(time.time())
    ids = col.get(where={"expires_at": {"$lte": now}}, include=[])["ids"]
    if ids:
        col.delete(ids=ids)
    return len(ids)


def delete_patient_memory(patient_id: str, collection: Collection | None = None) -> None:
    """Right to erasure. Caller writes the audit_log row."""
    (collection or get_collection(PATIENT_MEMORY)).delete(where={"patient_id": patient_id})
