"""Separate user watches from replayable source data."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0008_watches"
down_revision = "0007_activity_images"
branch_labels = None
depends_on = None


def upgrade():
    schema = op.get_context().opts.get("version_table_schema")
    op.add_column("activity_versions", sa.Column("watch_context", JSONB), schema=schema)
    op.create_table(
        "watches",
        sa.Column("id", sa.Text, primary_key=True),
        sa.Column("kind", sa.Text, nullable=False),
        sa.Column("label", sa.Text, nullable=False),
        sa.Column("version", sa.Text, nullable=False),
        sa.Column("seen_version", sa.Text, nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint("kind IN ('activity', 'reward')", name="kind"),
        schema=schema,
    )


def downgrade():
    schema = op.get_context().opts.get("version_table_schema")
    op.drop_table("watches", schema=schema)
    op.drop_column("activity_versions", "watch_context", schema=schema)
