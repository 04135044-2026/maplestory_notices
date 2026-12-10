"""Initial reward classification storage shared by metadata and migration 0023."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from app.reward_classes import FINE_SQL


def tables(metadata):
    def fields():
        return [
            sa.Column("normalized_name", sa.Text, nullable=False),
            sa.Column("fine", sa.Text),
            sa.Column(
                "not_item", sa.Boolean, nullable=False, server_default=sa.false()
            ),
            sa.Column(
                "uncertain", sa.Boolean, nullable=False, server_default=sa.false()
            ),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.CheckConstraint(FINE_SQL, name="known_reward_fine"),
            sa.CheckConstraint("normalized_name <> ''", name="nonempty_reward_name"),
        ]

    model = sa.Table(
        "reward_class_models",
        metadata,
        *fields(),
        sa.Column("model", sa.Text, nullable=False),
        sa.Column("prompt_version", sa.Text, nullable=False),
        sa.PrimaryKeyConstraint("normalized_name"),
        sa.CheckConstraint(
            "fine IS NOT NULL OR uncertain", name="invalid_is_uncertain"
        ),
    )
    corrections = sa.Table(
        "reward_class_corrections",
        metadata,
        *fields(),
        sa.Column("version", sa.Integer, nullable=False),
        sa.Column("cleared", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.PrimaryKeyConstraint("normalized_name", "version"),
        sa.CheckConstraint("version > 0", name="positive_class_version"),
        sa.CheckConstraint("fine IS NOT NULL OR cleared", name="correction_or_clear"),
    )
    return model, corrections


def job_table(metadata):
    table = sa.Table(
        "reward_class_jobs",
        metadata,
        sa.Column("id", sa.Text, primary_key=True),
        sa.Column("slot", sa.Integer, nullable=False, server_default="1"),
        sa.Column("status", sa.Text, nullable=False),
        sa.Column("step", sa.Text, nullable=False),
        sa.Column("inputs", JSONB, nullable=False),
        sa.Column("processed", sa.Integer, nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("error", sa.Text),
        sa.CheckConstraint("slot = 1", name="single_reward_job_slot"),
        sa.CheckConstraint(
            "status IN ('queued','running','done','failed')",
            name="known_reward_job_status",
        ),
        sa.CheckConstraint(
            "step IN ('queued','thinking','applying','done','failed')",
            name="known_reward_job_step",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(inputs) = 'array' AND processed >= 0 "
            "AND processed <= jsonb_array_length(inputs)",
            name="reward_job_progress",
        ),
    )
    sa.Index(
        "uq_active_reward_class_job",
        table.c.slot,
        unique=True,
        postgresql_where=table.c.status.in_(["queued", "running"]),
    )
    return table
