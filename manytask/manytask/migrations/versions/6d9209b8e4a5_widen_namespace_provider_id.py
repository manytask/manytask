"""Store large SourceCraft organization IDs on namespaces.

Revision ID: 6d9209b8e4a5
Revises: d2e3f4a5b6c7
"""

import sqlalchemy as sa
from alembic import op

revision = "6d9209b8e4a5"
down_revision = "d2e3f4a5b6c7"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column("namespaces", "gitlab_group_id", existing_type=sa.Integer(), type_=sa.BigInteger())


def downgrade() -> None:
    op.alter_column("namespaces", "gitlab_group_id", existing_type=sa.BigInteger(), type_=sa.Integer())
