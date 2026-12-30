"""Retain legacy columns for rollback and keep artwork independent of imports."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

from app.infographic_storage import storage_tables

revision = "0033_infographic_storage"
down_revision = "0032_image_rules"
branch_labels = None
depends_on = None


def upgrade():
    schema = op.get_context().opts.get("version_table_schema")
    for table in storage_tables(sa.MetaData(schema=schema)):
        table.create(op.get_bind())
    op.add_column(
        "infographic_versions",
        sa.Column("document", JSONB(none_as_null=True)),
        schema=schema,
    )


def downgrade():
    schema = op.get_context().opts.get("version_table_schema")
    tables = storage_tables(sa.MetaData(schema=schema))
    conn = op.get_bind()
    documents = sa.table("infographic_versions", sa.column("document"), schema=schema)
    if conn.scalar(
        sa.select(sa.exists().where(documents.c.document.is_not(None)))
    ) or any(
        conn.scalar(sa.select(sa.exists().select_from(table))) for table in tables
    ):
        raise ValueError("Preserve infographic versions and images before downgrade")
    op.drop_column("infographic_versions", "document", schema=schema)
    for table in reversed(tables):
        table.drop(conn)
