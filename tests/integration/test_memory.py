"""Needs `docker compose up -d`, `alembic upgrade head` and `python -m app.memory.setup`."""

import hashlib
import math
import operator
import re
import uuid
from typing import Annotated, TypedDict

import pytest
import sqlalchemy as sa
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.graph import END, START, StateGraph

from app.memory import vector_store as vs
from app.memory.checkpointer import make_pool
from app.memory.models import get_engine


def fake_embedder(texts: list[str], task_type: str) -> list[list[float]]:
    """Deterministic bag-of-words hashing: similar wording -> similar vectors, no API calls."""
    out = []
    for text in texts:
        v = [0.0] * 64
        for word in re.findall(r"[a-z]+", text.lower()):
            v[int(hashlib.md5(word.encode()).hexdigest(), 16) % 64] += 1
        norm = math.sqrt(sum(x * x for x in v)) or 1.0
        out.append([x / norm for x in v])
    return out


# ---------- checkpoints ----------


class S(TypedDict):
    log: Annotated[list[str], operator.add]


def build(saver):
    g = StateGraph(S)
    g.add_node("step", lambda s: {"log": ["ran"]})
    g.add_edge(START, "step")
    g.add_edge("step", END)
    return g.compile(checkpointer=saver)


def test_checkpoint_survives_new_process_and_can_be_deleted():
    tid = str(uuid.uuid4())
    cfg = {"configurable": {"thread_id": tid}}
    with make_pool(max_size=2) as pool:
        build(PostgresSaver(pool)).invoke({"log": []}, cfg)
    # a fresh pool + saver stands in for another worker process
    with make_pool(max_size=2) as pool:
        saver = PostgresSaver(pool)
        graph = build(saver)
        assert graph.get_state(cfg).values["log"] == ["ran"]
        graph.invoke({"log": []}, cfg)  # same thread continues, reducer appends
        assert graph.get_state(cfg).values["log"] == ["ran", "ran"]
        saver.delete_thread(tid)
        assert graph.get_state(cfg).values == {}


# ---------- audit_log ----------


def test_audit_log_is_append_only():
    tid = uuid.uuid4()
    with get_engine().begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO audit_log (thread_id, actor, event, payload_hash, payload) "
                "VALUES (:t, 'system', 'test', 'h', '{}')"
            ),
            {"t": tid},
        )
    for stmt in (
        "UPDATE audit_log SET actor='x' WHERE thread_id=:t",
        "DELETE FROM audit_log WHERE thread_id=:t",
    ):
        with pytest.raises(sa.exc.DBAPIError, match="append-only"), get_engine().begin() as conn:
            conn.execute(sa.text(stmt), {"t": tid})


# ---------- chroma ----------


@pytest.fixture
def collection():
    name = f"test_{uuid.uuid4().hex[:8]}"
    col = vs.get_collection(name)
    yield col
    vs.get_client().delete_collection(name)


CHEST = """<!-- specialty: cardiology; doc_version: v1 -->
# Chest pain
## Red flags
Chest pain with sweating and shortness of breath is an emergency.
"""
HEADACHE = """<!-- specialty: neurology; doc_version: v1 -->
# Headache
## Red flags
Sudden severe headache with weakness or speech difficulty is an emergency.
"""


def test_guideline_ingest_query_and_version_replace(collection):
    assert vs.ingest_guideline(CHEST, "chest.md", fake_embedder, collection) == 1
    vs.ingest_guideline(HEADACHE, "headache.md", fake_embedder, collection)
    vs.ingest_guideline(CHEST, "chest.md", fake_embedder, collection)  # idempotent
    assert collection.count() == 2

    hits = vs.query_guidelines(
        "chest pain sweating", k=2, embedder=fake_embedder, collection=collection, max_distance=2
    )
    assert hits[0]["source"] == "chest.md"
    assert {"chunk_id", "text", "source", "section", "score"} <= hits[0].keys()

    only_neuro = vs.query_guidelines(
        "chest pain",
        where={"specialty": "neurology"},
        embedder=fake_embedder,
        collection=collection,
        max_distance=2,
    )
    assert [h["source"] for h in only_neuro] == ["headache.md"]

    strict = vs.query_guidelines(
        "completely unrelated banana",
        embedder=fake_embedder,
        collection=collection,
        max_distance=0.05,
    )
    assert strict == []

    # new version of a source replaces the old chunks
    v2 = CHEST.replace("v1", "v2") + "\n## Lower risk\nChest wall pain on pressing.\n"
    vs.ingest_guideline(v2, "chest.md", fake_embedder, collection)
    chest = collection.get(where={"source": "chest.md"})["metadatas"]
    assert len(chest) == 2 and all(m["doc_version"] == "v2" for m in chest)


def test_patient_memory_expiry_and_erasure(collection):
    day = 86_400
    vs.save_patient_summary("pt_1", "t_old", "old visit", 4, fake_embedder, collection, now=1_000)
    vs.save_patient_summary(
        "pt_1", "t_new", "new visit", 3, fake_embedder, collection, now=1_000 + day
    )
    vs.save_patient_summary("pt_2", "t_other", "other", None, fake_embedder, collection, now=1_000)

    rows = vs.recall_patient_history("pt_1", collection, now=2_000 + day)
    assert [r["summary"] for r in rows] == ["new visit", "old visit"]
    assert rows[0]["esi_level"] == 3

    ttl = rows[1]["expires_at"] - rows[1]["created_at"]
    after_old_expiry = 1_000 + ttl + 1
    assert [
        r["thread_id"] for r in vs.recall_patient_history("pt_1", collection, now=after_old_expiry)
    ] == ["t_new"]
    assert vs.purge_expired_memory(collection, now=after_old_expiry) == 2  # pt_1 old + pt_2
    assert collection.count() == 1

    vs.delete_patient_memory("pt_1", collection)
    assert collection.count() == 0
