"""Preserve read-only note presentation without changing historical facts."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0005_activity_note_context"
down_revision = "0004_name_search_context"
branch_labels = None
depends_on = None


def upgrade():
    schema = op.get_context().opts.get("version_table_schema")
    op.add_column(
        "activity_versions", sa.Column("note_context", JSONB()), schema=schema
    )


def downgrade():
    schema = op.get_context().opts.get("version_table_schema")
    op.drop_column("activity_versions", "note_context", schema=schema)
