"""Allow shared organization bindings and provider-native IDs."""

import sqlalchemy as sa
from alembic import op

revision = "6d9209b8e4a6"
down_revision = "6d9209b8e4a5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint("uq_namespaces_gitlab_group_id", "namespaces", type_="unique")
    op.alter_column(
        "namespaces", "gitlab_group_id", existing_type=sa.BigInteger(), type_=sa.String(),
        postgresql_using="gitlab_group_id::text",
    )
    op.create_index(
        "uq_namespaces_dedicated_group", "namespaces", ["gitlab_group_id"], unique=True,
        postgresql_where=sa.text("gitlab_group_id NOT LIKE 'rms:%'"),
    )


def downgrade() -> None:
    has_organization = op.get_bind().scalar(
        sa.text("SELECT EXISTS (SELECT 1 FROM namespaces WHERE gitlab_group_id LIKE 'rms:%')")
    )
    if has_organization:
        raise RuntimeError("Reassign provider-native namespace bindings before downgrading to integer group IDs")
    op.drop_index("uq_namespaces_dedicated_group", table_name="namespaces")
    op.alter_column(
        "namespaces", "gitlab_group_id", existing_type=sa.String(), type_=sa.BigInteger(),
        postgresql_using="gitlab_group_id::bigint",
    )
    op.create_unique_constraint("uq_namespaces_gitlab_group_id", "namespaces", ["gitlab_group_id"])
