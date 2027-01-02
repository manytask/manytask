"""Keep the original score input for versioned submission retries.

Revision ID: d2a3a72e6a2b
Revises: 91d20c1efa23
"""

import sqlalchemy as sa
from alembic import op

revision = "d2a3a72e6a2b"
down_revision = "91d20c1efa23"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("submissions", sa.Column("score_input", sa.String(), nullable=True))


def downgrade() -> None:
    op.drop_column("submissions", "score_input")
