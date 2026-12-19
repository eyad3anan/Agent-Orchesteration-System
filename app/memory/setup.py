"""Create LangGraph checkpoint tables. Run once: `uv run python -m app.memory.setup`.

App tables are created by Alembic (`uv run alembic upgrade head`), not here.
"""

from app.memory.checkpointer import get_checkpointer

if __name__ == "__main__":
    get_checkpointer().setup()
    print("checkpoint tables ready")
