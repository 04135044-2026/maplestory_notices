"""Persist catalog ordering and the context needed for read-only name search."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0004_name_search_context"
down_revision = "0003_period_source_presence"
branch_labels = None
depends_on = None


def upgrade():
    schema = op.get_context().opts.get("version_table_schema")
    op.add_column("activities", sa.Column("catalog_order", sa.Integer()), schema=schema)
    op.add_column("periods", sa.Column("search_context", JSONB()), schema=schema)
    op.add_column("rewards", sa.Column("search_context", JSONB()), schema=schema)


def downgrade():
    schema = op.get_context().opts.get("version_table_schema")
    op.drop_column("rewards", "search_context", schema=schema)
    op.drop_column("periods", "search_context", schema=schema)
    op.drop_column("activities", "catalog_order", schema=schema)
