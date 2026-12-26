"""Register provider push events and distinct CI runs.

Revision ID: 91d20c1efa23
Revises: e4f5a6b7c8d9
"""

import sqlalchemy as sa
from alembic import op

revision = "91d20c1efa23"
down_revision = "e4f5a6b7c8d9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "submission_pushes",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "user_on_course_id",
            sa.Integer(),
            sa.ForeignKey("users_on_courses.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("provider", sa.String(), nullable=False),
        sa.Column("event_id", sa.String(), nullable=False),
        sa.Column("repository_id", sa.String(), nullable=False),
        sa.Column("revision_sha", sa.String(), nullable=False),
        sa.Column("before_sha", sa.String(), nullable=True),
        sa.Column("received_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("provider", "event_id", name="uq_submission_pushes_provider_event"),
    )
    op.create_index("ix_submission_pushes_user_on_course_id", "submission_pushes", ["user_on_course_id"])
    op.create_table(
        "submission_runs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("push_id", sa.Integer(), sa.ForeignKey("submission_pushes.id", ondelete="CASCADE"), nullable=False),
        sa.Column("provider_run_id", sa.String(), nullable=False),
        sa.Column("tasks", sa.JSON(), nullable=False),
        sa.Column("config_version", sa.String(), nullable=False),
        sa.Column("checker_version", sa.String(), nullable=False),
        sa.Column("run_url", sa.String(), nullable=True),
        sa.UniqueConstraint("push_id", "provider_run_id", name="uq_submission_runs_push_run"),
    )
    op.add_column("submissions", sa.Column("run_id", sa.Integer(), nullable=True))
    op.add_column("submissions", sa.Column("response_score", sa.Integer(), nullable=True))
    op.create_foreign_key(
        "fk_submissions_run_id_submission_runs",
        "submissions",
        "submission_runs",
        ["run_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_unique_constraint("uq_submissions_run_task", "submissions", ["run_id", "task_id"])


def downgrade() -> None:
    op.drop_constraint("uq_submissions_run_task", "submissions", type_="unique")
    op.drop_constraint("fk_submissions_run_id_submission_runs", "submissions", type_="foreignkey")
    op.drop_column("submissions", "response_score")
    op.drop_column("submissions", "run_id")
    op.drop_table("submission_runs")
    op.drop_index("ix_submission_pushes_user_on_course_id", table_name="submission_pushes")
    op.drop_table("submission_pushes")
