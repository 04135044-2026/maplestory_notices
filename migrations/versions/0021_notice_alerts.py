"""Persist notification deduplication, retries and the first-list baseline."""

import sqlalchemy as sa
from alembic import op

revision = "0021_notice_alerts"
down_revision = "0020_qa_scope_and_progress"
branch_labels = None
depends_on = None


def upgrade():
    schema = op.get_context().opts.get("version_table_schema")
    op.create_table(
        "notice_alerts",
        sa.Column("url", sa.Text, primary_key=True),
        sa.Column("current_title", sa.Text, nullable=False),
        sa.Column("published_date", sa.Date, nullable=False),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_notified_title", sa.Text),
        sa.Column("state", sa.Text, nullable=False),
        sa.Column("attempts", sa.Integer, nullable=False, server_default="0"),
        sa.Column("last_error", sa.Text),
        sa.Column("last_sent_at", sa.DateTime(timezone=True)),
        sa.Column("is_update", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint(
            "state IN ('skipped', 'pending', 'sent', 'failed')",
            name="known_alert_state",
        ),
        sa.CheckConstraint("attempts BETWEEN 0 AND 5", name="bounded_alert_attempts"),
        schema=schema,
    )
    op.create_table(
        "notice_alert_state",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("initialized_at", sa.DateTime(timezone=True)),
        sa.Column("last_checked_at", sa.DateTime(timezone=True)),
        sa.Column("last_error", sa.Text),
        sa.Column("retry_until", sa.DateTime(timezone=True)),
        sa.CheckConstraint("id = 1", name="singleton_alert_state"),
        schema=schema,
    )


def downgrade():
    schema = op.get_context().opts.get("version_table_schema")
    op.drop_table("notice_alert_state", schema=schema)
    op.drop_table("notice_alerts", schema=schema)
