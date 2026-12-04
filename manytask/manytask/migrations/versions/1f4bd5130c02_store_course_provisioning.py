"""Store the progress of a course provisioning operation.

Revision ID: 1f4bd5130c02
Revises: 1f4bd5130c01
"""

import sqlalchemy as sa

from alembic import op

revision = "1f4bd5130c02"
down_revision = "1f4bd5130c01"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("courses", sa.Column("provisioning", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("courses", "provisioning")
