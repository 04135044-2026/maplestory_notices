"""Persist the website QA search scope without changing existing histories."""

import sqlalchemy as sa
from alembic import op

revision = "0020_qa_scope_and_progress"
down_revision = "0019_site_player_qa"
branch_labels = None
depends_on = None


def upgrade():
    schema = op.get_context().opts.get("version_table_schema")
    # Existing answers were generated over all states; preserve that provenance.
    op.add_column(
        "qa_questions",
        sa.Column("include_all", sa.Boolean, nullable=False, server_default=sa.true()),
        schema=schema,
    )
    op.alter_column(
        "qa_questions", "include_all", server_default=sa.false(), schema=schema
    )


def downgrade():
    schema = op.get_context().opts.get("version_table_schema")
    op.drop_column("qa_questions", "include_all", schema=schema)
