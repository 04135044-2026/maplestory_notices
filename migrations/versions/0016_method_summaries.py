"""Retain method summary inputs and every fact citation independently of imports."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0016_method_summaries"
down_revision = "0015_notice_rule_upgrades"
branch_labels = None
depends_on = None


def upgrade():
    schema = op.get_context().opts.get("version_table_schema")
    target = schema + "." if schema else ""
    op.create_unique_constraint(
        "uq_facts_summary_binding",
        "facts",
        ["id", "activity_version_id", "activity_id", "snapshot_id"],
        schema=schema,
    )
    op.create_table(
        "method_summaries",
        *[
            sa.Column(name, sa.Text, primary_key=name == "id", nullable=False)
            for name in (
                "id",
                "run_id",
                "method_id",
                "activity_version_id",
                "activity_id",
                "snapshot_id",
            )
        ],
        *[
            sa.Column(name, sa.String(64), nullable=False)
            for name in ("input_hash", "split_hash", "prompt_hash")
        ],
        sa.Column("prompt_version", sa.Text, nullable=False),
        sa.Column("status", sa.Text, nullable=False),
        sa.Column("input", JSONB, nullable=False),
        sa.Column("fact_ids", JSONB, nullable=False),
        sa.Column("missing_information", sa.Text, nullable=False),
        sa.Column("trace", JSONB, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("status IN ('generated', 'no_text')", name="summary_status"),
        sa.ForeignKeyConstraint(
            ["run_id", "snapshot_id"],
            [target + "processing_runs.id", target + "processing_runs.snapshot_id"],
        ),
        sa.ForeignKeyConstraint(
            ["method_id", "activity_version_id", "activity_id"],
            [
                target + "method_versions.method_id",
                target + "method_versions.activity_version_id",
                target + "method_versions.activity_id",
            ],
        ),
        schema=schema,
    )
    op.create_table(
        "fact_sources",
        sa.Column("fact_id", sa.Text, primary_key=True),
        sa.Column("source_id", sa.Text, primary_key=True),
        *[
            sa.Column(name, sa.Text, nullable=False)
            for name in ("activity_version_id", "activity_id", "snapshot_id")
        ],
        sa.Column("position", sa.Integer, nullable=False),
        sa.UniqueConstraint("fact_id", "position"),
        sa.CheckConstraint("position >= 0", name="citation_position"),
        sa.ForeignKeyConstraint(
            ["fact_id", "activity_version_id", "activity_id", "snapshot_id"],
            [
                target + "facts.id",
                target + "facts.activity_version_id",
                target + "facts.activity_id",
                target + "facts.snapshot_id",
            ],
        ),
        sa.ForeignKeyConstraint(
            ["activity_id", "activity_version_id", "snapshot_id", "source_id"],
            [
                target + "activity_blocks.activity_id",
                target + "activity_blocks.activity_version_id",
                target + "activity_blocks.snapshot_id",
                target + "activity_blocks.source_id",
            ],
        ),
        schema=schema,
    )


def downgrade():
    schema = op.get_context().opts.get("version_table_schema")
    prefix = f'"{schema}".' if schema else ""
    if op.get_bind().scalar(
        sa.text(
            f"SELECT EXISTS(SELECT 1 FROM {prefix}method_summaries) "
            f"OR EXISTS(SELECT 1 FROM {prefix}fact_sources)"
        )
    ):
        raise ValueError("Cannot downgrade while method summary history exists")
    op.drop_table("method_summaries", schema=schema)
    op.drop_table("fact_sources", schema=schema)
    op.drop_constraint(
        "uq_facts_summary_binding", "facts", type_="unique", schema=schema
    )
