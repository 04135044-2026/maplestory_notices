"""Derived matches and append-only decisions have different lifetimes."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB


def tables(metadata):
    matches = sa.Table(
        "routine_matches",
        metadata,
        sa.Column(
            "activity_id", sa.Text, sa.ForeignKey("activities.id"), primary_key=True
        ),
        sa.Column("evidence", JSONB, nullable=False),
    )
    choices = sa.Table(
        "routine_choices",
        metadata,
        sa.Column(
            "activity_id", sa.Text, sa.ForeignKey("activities.id"), primary_key=True
        ),
        sa.Column("version", sa.Integer, primary_key=True),
        sa.Column("decision", JSONB, nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint("version > 0", name="positive_routine_version"),
    )
    return matches, choices
