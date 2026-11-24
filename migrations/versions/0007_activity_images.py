"""Preserve official image metadata and version-specific placement context."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0007_activity_images"
down_revision = "0006_note_source_references"
branch_labels = None
depends_on = None


def upgrade():
    schema = op.get_context().opts.get("version_table_schema")
    op.add_column("image_assets", sa.Column("mime", sa.Text()), schema=schema)
    op.add_column(
        "activity_versions",
        sa.Column("image_context", postgresql.JSONB()),
        schema=schema,
    )
    op.create_table(
        "image_records",
        sa.Column("url", sa.Text(), primary_key=True),
        sa.Column(
            "asset_sha256",
            sa.Text(),
            sa.ForeignKey(f"{schema + '.' if schema else ''}image_assets.sha256"),
        ),
        sa.Column("version", sa.Text()),
        sa.Column("selected", sa.Boolean()),
        sa.Column("selected_for", postgresql.JSONB()),
        sa.Column("appearance", sa.Text()),
        sa.Column("verified_text", postgresql.JSONB()),
        schema=schema,
    )


def downgrade():
    schema = op.get_context().opts.get("version_table_schema")
    op.drop_table("image_records", schema=schema)
    op.drop_column("activity_versions", "image_context", schema=schema)
    op.drop_column("image_assets", "mime", schema=schema)
