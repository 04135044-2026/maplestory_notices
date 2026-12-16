"""Append-only per-activity infographic settings, independent of imported rows."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0027_infographic_versions"
down_revision = "0026_cash_slot_corrections"
branch_labels = None
depends_on = None


def upgrade():
    schema = op.get_context().opts.get("version_table_schema")
    target = schema + "." if schema else ""
    op.create_table(
        "infographic_versions",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("activity_id", sa.Text, nullable=False),
        sa.Column("big_number", sa.Text, nullable=False),
        sa.Column("number_label", sa.Text, nullable=False),
        sa.Column("advice", sa.Text, nullable=False),
        sa.Column("selected_rewards", JSONB, nullable=False),
        sa.Column("selected_methods", JSONB(none_as_null=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.ForeignKeyConstraint(["activity_id"], [target + "activities.id"]),
        sa.CheckConstraint("char_length(big_number) <= 8", name="big_number_length"),
        sa.CheckConstraint(
            "char_length(number_label) <= 12", name="number_label_length"
        ),
        sa.CheckConstraint("char_length(advice) <= 40", name="advice_length"),
        sa.CheckConstraint(
            "jsonb_typeof(selected_rewards) = 'array' AND "
            "jsonb_array_length(selected_rewards) <= 5",
            name="selected_rewards_limit",
        ),
        schema=schema,
    )
    op.create_index(
        "ix_infographic_versions_activity",
        "infographic_versions",
        ["activity_id", "id"],
        schema=schema,
    )


def downgrade():
    op.drop_table(
        "infographic_versions", schema=op.get_context().opts.get("version_table_schema")
    )
