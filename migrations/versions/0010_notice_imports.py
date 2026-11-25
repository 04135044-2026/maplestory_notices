"""Track single-notice checks, source history and original import failures."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0010_notice_imports"
down_revision = "0009_correction_versions"
branch_labels = None
depends_on = None


def upgrade():
    schema = op.get_context().opts.get("version_table_schema")
    prefix = schema + "." if schema else ""
    for name in ("notice_registry", "notice_imports"):
        columns = [
            sa.Column(
                "notice_id",
                sa.Text,
                primary_key=name == "notice_registry",
                nullable=False,
            ),
            sa.Column("checked_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("snapshot_id", sa.Text),
            sa.Column("result", JSONB, nullable=False),
            sa.ForeignKeyConstraint(["notice_id"], [prefix + "notices.id"]),
            sa.ForeignKeyConstraint(
                ["snapshot_id", "notice_id"],
                [prefix + "source_snapshots.id", prefix + "source_snapshots.notice_id"],
            ),
        ]
        if name == "notice_registry":
            columns += [
                sa.Column("published_date", sa.Date),
                sa.Column("attempts", sa.Integer, nullable=False),
                sa.CheckConstraint("attempts > 0", name="positive_attempts"),
            ]
        else:
            columns += [
                sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
                sa.Column("attempt", sa.Integer, nullable=False),
                sa.Column("error_type", sa.Text),
                sa.Column("error_message", sa.Text),
                sa.Column("traceback", sa.Text),
                sa.UniqueConstraint("notice_id", "attempt"),
                sa.CheckConstraint("attempt > 0", name="positive_attempt"),
            ]
        op.create_table(name, *columns, schema=schema)
    op.create_index(
        "ix_notice_registry_checked",
        "notice_registry",
        ["checked_at", "notice_id"],
        schema=schema,
    )


def downgrade():
    schema = op.get_context().opts.get("version_table_schema")
    op.drop_table("notice_imports", schema=schema)
    op.drop_table("notice_registry", schema=schema)
