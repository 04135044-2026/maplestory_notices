"""Persist navigation candidate skip preferences independently of imports."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0017_hidden_notice_skips"
down_revision = "0016_method_summaries"
branch_labels = None
depends_on = None


def upgrade():
    schema = op.get_context().opts.get("version_table_schema")
    op.create_table(
        "hidden_notice_skips",
        sa.Column("url", sa.Text, primary_key=True),
        sa.Column("title", sa.Text, nullable=False),
        sa.Column("sources", JSONB, nullable=False),
        sa.Column("skipped", sa.Boolean, nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        schema=schema,
    )


def downgrade():
    schema = op.get_context().opts.get("version_table_schema")
    if op.get_bind().scalar(
        sa.text(
            "SELECT EXISTS (SELECT 1 FROM "
            + ('"' + schema + '".' if schema else "")
            + "hidden_notice_skips)"
        )
    ):
        raise ValueError("Cannot remove saved navigation preferences")
    op.drop_table("hidden_notice_skips", schema=schema)
