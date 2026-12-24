"""Add forks: what a recorded run did when one of its results was changed.

Mirrors trazo_server.store.models.forks (hand-kept in sync, same
convention as 0001_baseline.py).

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-25

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "forks",
        sa.Column("fork_id", sa.Text, primary_key=True),
        sa.Column("run_id", sa.Text, sa.ForeignKey("runs.run_id"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("report", postgresql.JSONB, nullable=False),
    )
    op.create_index("forks_run", "forks", ["run_id", "fork_id"])


def downgrade() -> None:
    op.drop_index("forks_run", table_name="forks")
    op.drop_table("forks")
