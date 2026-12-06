"""Record per-question QA results and credential source without credential values."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0019_site_player_qa"
down_revision = "0018_model_calls"
branch_labels = None
depends_on = None


def upgrade():
    schema = op.get_context().opts.get("version_table_schema")
    op.add_column(
        "model_calls",
        sa.Column("key_source", sa.Text, nullable=False, server_default="網站"),
        schema=schema,
    )
    op.create_table(
        "qa_questions",
        sa.Column("id", sa.Text, primary_key=True),
        sa.Column("question", sa.Text, nullable=False),
        sa.Column("activity_id", sa.Text),
        sa.Column("status", sa.Text, nullable=False),
        sa.Column("asked_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True)),
        sa.Column("answer", JSONB),
        sa.Column("incomplete", sa.Boolean),
        sa.Column("refused", sa.Boolean),
        sa.Column("reason", sa.Text),
        sa.Column("candidates", JSONB, nullable=False, server_default="[]"),
        sa.Column("error_type", sa.Text),
        sa.Column("error_message", sa.String(500)),
        sa.Column("key_source", sa.Text, nullable=False),
        sa.Column("now", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('pending', 'running', 'done', 'failed')", name="known_qa_status"
        ),
        sa.CheckConstraint(
            "key_source IN ('網站', '自備')", name="known_qa_key_source"
        ),
        sa.CheckConstraint(
            "char_length(question) BETWEEN 1 AND 300", name="qa_question_length"
        ),
        schema=schema,
    )
    op.create_index(
        "ix_qa_questions_asked_at", "qa_questions", ["asked_at"], schema=schema
    )
    op.create_table(
        "qa_daily_usage",
        sa.Column("day", sa.Date, primary_key=True),
        sa.Column("used", sa.Integer, nullable=False),
        sa.CheckConstraint("used >= 0", name="qa_usage_nonnegative"),
        schema=schema,
    )


def downgrade():
    schema = op.get_context().opts.get("version_table_schema")
    questions = sa.table("qa_questions", schema=schema)
    usage = sa.table("qa_daily_usage", schema=schema)
    calls = sa.table("model_calls", sa.column("key_source"), schema=schema)
    if (
        op.get_bind().scalar(sa.select(sa.exists().select_from(usage)))
        or op.get_bind().scalar(sa.select(sa.exists().select_from(questions)))
        or op.get_bind().scalar(
            sa.select(
                sa.exists().select_from(calls).where(calls.c.key_source != "網站")
            )
        )
    ):
        raise ValueError("Cannot remove saved QA records or credential sources")
    op.drop_index("ix_qa_questions_asked_at", table_name="qa_questions", schema=schema)
    op.drop_table("qa_questions", schema=schema)
    op.drop_table("qa_daily_usage", schema=schema)
    op.drop_column("model_calls", "key_source", schema=schema)
