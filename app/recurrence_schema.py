"""Versioned maintainer evidence, separate from official periods."""

import sqlalchemy as sa


def table(metadata):
    return sa.Table(
        "recurrence_anchors",
        metadata,
        sa.Column("activity_id", sa.Text, primary_key=True),
        sa.Column("version", sa.Integer, primary_key=True),
        sa.Column("anchor", sa.JSON, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["activity_id"], ["activities.id"]),
        sa.CheckConstraint("version > 0", name="positive_recurrence_version"),
    )
