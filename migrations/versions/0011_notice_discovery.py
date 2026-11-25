"""Store bounded discovery checks and durable per-notice source jobs."""

import sqlalchemy as sa
from alembic import op

revision = "0011_notice_discovery"
down_revision = "0010_notice_imports"
branch_labels = None
depends_on = None


def upgrade():
    schema = op.get_context().opts.get("version_table_schema")
    prefix = schema + "." if schema else ""
    errors = ("error_type", "error_message", "traceback", "public_message")
    op.create_table(
        "discovery_runs",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("start_date", sa.Date, nullable=False),
        sa.Column("end_date", sa.Date, nullable=False),
        *[
            sa.Column(name, sa.Integer, nullable=False)
            for name in (
                "pages",
                "candidate_count",
                "selected_count",
                "saved_count",
                "changed_count",
            )
        ],
        *[sa.Column(name, sa.Text) for name in errors],
        schema=schema,
    )
    op.create_table(
        "notice_jobs",
        sa.Column("notice_id", sa.Text, primary_key=True),
        sa.Column("run_id", sa.BigInteger, nullable=False),
        sa.Column("published_date", sa.Date),
        sa.Column("state", sa.Text, nullable=False),
        sa.Column("priority", sa.Integer, nullable=False),
        sa.Column("queued_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("attempts", sa.Integer, nullable=False),
        sa.Column("saved", sa.Boolean, nullable=False),
        *[sa.Column(name, sa.Text) for name in errors],
        sa.ForeignKeyConstraint(["notice_id"], [prefix + "notices.id"]),
        sa.ForeignKeyConstraint(["run_id"], [prefix + "discovery_runs.id"]),
        sa.CheckConstraint(
            "state IN ('pending','done','failed','removed')", name="state"
        ),
        sa.CheckConstraint("attempts >= 0", name="attempts"),
        schema=schema,
    )
    op.create_index(
        "ix_notice_jobs_work",
        "notice_jobs",
        ["state", "priority", "queued_at", "notice_id"],
        schema=schema,
    )


def downgrade():
    schema = op.get_context().opts.get("version_table_schema")
    op.drop_table("notice_jobs", schema=schema)
    op.drop_table("discovery_runs", schema=schema)
