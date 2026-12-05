"""Store model attempt metadata independently of imported sources."""

import sqlalchemy as sa
from alembic import op

revision = "0018_model_calls"
down_revision = "0017_hidden_notice_skips"
branch_labels = None
depends_on = None


def upgrade():
    schema = op.get_context().opts.get("version_table_schema")
    op.create_table(
        "model_calls",
        sa.Column("run_id", sa.Text, primary_key=True),
        sa.Column("target_key", sa.Text, primary_key=True),
        sa.Column("attempt_number", sa.Integer, primary_key=True),
        sa.Column("purpose", sa.Text, nullable=False),
        sa.Column("method_id", sa.Text),
        sa.Column("provider", sa.Text, nullable=False),
        sa.Column("configured_model", sa.Text, nullable=False),
        sa.Column("actual_model", sa.Text),
        sa.Column("fallback", sa.Boolean, nullable=False),
        sa.Column("retry", sa.Integer, nullable=False),
        sa.Column("success", sa.Boolean, nullable=False),
        sa.Column("http_status", sa.Integer),
        sa.Column("error_type", sa.Text),
        sa.Column("service_code", sa.Text),
        sa.Column("error_message", sa.String(500)),
        sa.Column("input_tokens", sa.BigInteger),
        sa.Column("output_tokens", sa.BigInteger),
        sa.Column("reasoning_tokens", sa.BigInteger),
        sa.Column("total_tokens", sa.BigInteger),
        sa.Column("duration_ms", sa.Float),
        sa.Column("retry_delay_seconds", sa.Float),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("time_precision", sa.Text, nullable=False),
        sa.Column("input_hash", sa.Text),
        sa.Column("input_chars", sa.Integer),
        schema=schema,
    )
    op.create_index(
        "ix_model_calls_occurred_at", "model_calls", ["occurred_at"], schema=schema
    )


def downgrade():
    schema = op.get_context().opts.get("version_table_schema")
    table = sa.table("model_calls", schema=schema)
    if op.get_bind().scalar(sa.select(sa.exists().select_from(table))):
        raise ValueError("Cannot remove saved model calls")
    op.drop_index("ix_model_calls_occurred_at", table_name="model_calls", schema=schema)
    op.drop_table("model_calls", schema=schema)
