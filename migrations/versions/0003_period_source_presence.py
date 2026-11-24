"""Preserve period source presence independently of a resolvable evidence link."""

import sqlalchemy as sa
from alembic import op

revision = "0003_period_source_presence"
down_revision = "0002_data_model"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Missing legacy links cannot distinguish absent from unresolvable sources.
    # Leave them unknown until a versioned import replays the original backup.
    op.add_column(
        "periods",
        sa.Column("source_present", sa.Boolean(), nullable=True),
        schema=op.get_context().opts.get("version_table_schema"),
    )


def downgrade() -> None:
    op.drop_column(
        "periods",
        "source_present",
        schema=op.get_context().opts.get("version_table_schema"),
    )
