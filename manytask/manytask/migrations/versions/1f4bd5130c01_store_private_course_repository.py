"""Store the verified private course repository.

Revision ID: 1f4bd5130c01
Revises: d2e3f4a5b6c7
"""

import sqlalchemy as sa

from alembic import op

revision = "1f4bd5130c01"
down_revision = "d2e3f4a5b6c7"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("courses", sa.Column("private_repo", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("courses", "private_repo")
