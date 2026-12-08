"""Keep receipts for replayable reports."""
from alembic import op
import sqlalchemy as sa

revision = "91d20c1efa42"
down_revision = "e4f5a6b7c8d9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("submissions", sa.Column("delivery_key", sa.String()))
    op.add_column("submissions", sa.Column("fingerprint", sa.String()))
    op.add_column("submissions", sa.Column("receipt_score", sa.Integer()))
    op.create_unique_constraint("uq_submission_delivery", "submissions", ["user_on_course_id", "task_id", "delivery_key"])


def downgrade() -> None:
    op.drop_constraint("uq_submission_delivery", "submissions", type_="unique")
    for column in ("receipt_score", "fingerprint", "delivery_key"):
        op.drop_column("submissions", column)
