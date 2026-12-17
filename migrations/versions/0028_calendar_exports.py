"""Track activity date and selected reminder versions at export time."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0028_calendar_exports"
down_revision = "0027_infographic_versions"
branch_labels = None
depends_on = None


def upgrade():
    schema = op.get_context().opts.get("version_table_schema")
    target = schema + "." if schema else ""
    op.create_table(
        "calendar_exports",
        sa.Column("activity_id", sa.Text, primary_key=True),
        sa.Column("version", sa.Text, nullable=False),
        sa.Column("reminder_versions", JSONB, nullable=False),
        sa.Column("exported_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["activity_id"], [target + "activities.id"]),
        sa.CheckConstraint(
            "jsonb_typeof(reminder_versions) = 'object'",
            name="reminder_versions_object",
        ),
        schema=schema,
    )


def downgrade():
    op.drop_table(
        "calendar_exports", schema=op.get_context().opts.get("version_table_schema")
    )
