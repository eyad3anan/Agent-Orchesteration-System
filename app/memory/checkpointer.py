"""Short-term memory: LangGraph checkpoints in Postgres, keyed by thread_id (docs/MEMORY_SCHEMA.md §1)."""

from functools import lru_cache

from langgraph.checkpoint.postgres import PostgresSaver
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from app.config import get_settings


def make_pool(url: str | None = None, max_size: int = 10) -> ConnectionPool:
    return ConnectionPool(
        url or get_settings().DATABASE_URL,
        min_size=1,
        max_size=max_size,
        # autocommit + dict_row are required by PostgresSaver; prepare_threshold=0 keeps PgBouncer happy
        kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
        open=True,
    )


@lru_cache
def get_checkpointer() -> PostgresSaver:
    """One pool + saver per process (Celery worker / API)."""
    return PostgresSaver(make_pool())
