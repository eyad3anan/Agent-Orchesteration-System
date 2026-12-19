"""tasks status awaiting_patient

Revision ID: 28d81dcb709c
Revises: d49cf68abbe7
Create Date: 2026-12-19 22:10:30.250850

"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "28d81dcb709c"
down_revision: str | Sequence[str] | None = "d49cf68abbe7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


OLD = ("queued", "running", "awaiting_approval", "escalated", "completed", "failed")
NEW = (
    "queued",
    "running",
    "awaiting_patient",
    "awaiting_approval",
    "escalated",
    "completed",
    "failed",
)


def _set_statuses(statuses: tuple[str, ...]) -> None:
    op.drop_constraint("tasks_status_check", "tasks", type_="check")
    op.create_check_constraint("tasks_status_check", "tasks", f"status IN {statuses}")


def upgrade() -> None:
    """Upgrade schema."""
    _set_statuses(NEW)


def downgrade() -> None:
    """Downgrade schema."""
    op.execute("UPDATE tasks SET status = 'completed' WHERE status = 'awaiting_patient'")
    _set_statuses(OLD)
