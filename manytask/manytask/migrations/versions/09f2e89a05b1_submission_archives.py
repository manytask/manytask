"""Record private archive state and verified manifest metadata.

Revision ID: 09f2e89a05b1
Revises: 91d20c1efa23
"""

import sqlalchemy as sa
from alembic import op

revision = "09f2e89a05b1"
down_revision = "91d20c1efa23"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("submission_pushes", sa.Column("archive_state", sa.String(), server_default="pending", nullable=False))
    op.add_column("submission_pushes", sa.Column("archive_key", sa.String(), nullable=True))
    op.add_column("submission_pushes", sa.Column("archive_sha256", sa.String(), nullable=True))
    op.add_column("submission_pushes", sa.Column("archive_size", sa.Integer(), nullable=True))
    op.add_column("submission_pushes", sa.Column("archive_manifest", sa.LargeBinary(), nullable=True))


def downgrade() -> None:
    for name in ("archive_manifest", "archive_size", "archive_sha256", "archive_key", "archive_state"):
        op.drop_column("submission_pushes", name)
