"""Needs `docker compose up -d` (Postgres, Redis, Chroma)."""

import chromadb
import psycopg
import pytest
import redis

from app.config import Settings


@pytest.fixture(scope="module")
def settings() -> Settings:
    return Settings(GEMINI_API_KEY="unused", GROQ_API_KEY="unused")


def test_postgres(settings):
    with psycopg.connect(settings.DATABASE_URL, connect_timeout=3) as conn:
        assert conn.execute("select 1").fetchone() == (1,)


def test_redis(settings):
    assert redis.from_url(settings.REDIS_URL, socket_timeout=3).ping()


def test_chroma(settings):
    assert chromadb.HttpClient(host=settings.CHROMA_HOST, port=settings.CHROMA_PORT).heartbeat() > 0
