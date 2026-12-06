"""Persist the website QA search scope and waiting step."""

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
    op.add_column(
        "qa_questions",
        sa.Column("step", sa.Text, nullable=False, server_default="queued"),
        schema=schema,
    )
    questions = sa.table(
        "qa_questions", sa.column("status"), sa.column("step"), schema=schema
    )
    op.execute(
        questions.update().values(
            step=sa.case(
                (questions.c.status == "running", "searching"),
                (questions.c.status == "done", "done"),
                (questions.c.status == "failed", "failed"),
                else_="queued",
            )
        )
    )
    op.create_check_constraint(
        "known_qa_step",
        "qa_questions",
        "step IN ('queued', 'searching', 'thinking', 'done', 'failed')",
        schema=schema,
    )


def downgrade():
    schema = op.get_context().opts.get("version_table_schema")
    op.drop_constraint("known_qa_step", "qa_questions", type_="check", schema=schema)
    op.drop_column("qa_questions", "step", schema=schema)
    op.drop_column("qa_questions", "include_all", schema=schema)
