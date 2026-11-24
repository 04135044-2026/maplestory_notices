"""Remove copied source prose while preserving historical note metadata."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0006_note_source_references"
down_revision = "0005_activity_note_context"
branch_labels = None
depends_on = None


def upgrade():
    versions = sa.table(
        "activity_versions",
        sa.column("id", sa.String),
        sa.column("note_context", JSONB),
        schema=op.get_context().opts.get("version_table_schema"),
    )
    connection = op.get_bind()
    for row in connection.execute(sa.select(versions)).mappings().all():
        original = row["note_context"]
        if original is None:
            continue
        context = dict(original)
        for key in ("eligibility", "shared_eligibility"):
            if isinstance(context.get(key), dict):
                context[key] = {k: v for k, v in context[key].items() if k != "text"}
        if isinstance(context.get("makeup"), list):
            context["makeup"] = [
                {k: v for k, v in value.items() if k != "text"}
                for value in context["makeup"]
            ]
        if context != original:
            connection.execute(
                versions.update()
                .where(versions.c.id == row["id"])
                .values(note_context=context)
            )


def downgrade():
    # Copied prose is intentionally not reconstructed; original blocks are retained.
    pass
