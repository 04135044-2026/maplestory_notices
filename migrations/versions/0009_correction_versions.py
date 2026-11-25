"""Keep each personal correction revision and migrate legacy overlays."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0009_correction_versions"
down_revision = "0008_watches"
branch_labels = None
depends_on = None


def tables():
    schema = op.get_context().opts.get("version_table_schema")
    return schema, f'"{schema}".' if schema else ""


def upgrade():
    schema, prefix = tables()
    target = schema + "." if schema else ""
    op.create_table(
        "correction_versions",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("activity_id", sa.Text, nullable=False),
        sa.Column("method_id", sa.Text),
        sa.Column("method_title", sa.Text, nullable=False),
        sa.Column("field", sa.Text, nullable=False),
        sa.Column("text", sa.Text, nullable=False),
        sa.Column("action", sa.Text, nullable=False),
        sa.Column("baseline", JSONB, nullable=False),
        sa.Column("origin", sa.Text, nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            "action IN ('save','remove','confirm','restore')", name="action"
        ),
        sa.CheckConstraint("origin IN ('web','node')", name="origin"),
        sa.ForeignKeyConstraint(["activity_id"], [target + "activities.id"]),
        sa.ForeignKeyConstraint(
            ["method_id", "activity_id"],
            [target + "methods.id", target + "methods.activity_id"],
        ),
        schema=schema,
    )
    op.create_index(
        "ix_correction_versions_scope",
        "correction_versions",
        ["activity_id", "method_id", "field", "id"],
        schema=schema,
    )
    op.execute(
        sa.text(f"""
        INSERT INTO {prefix}correction_versions
            (activity_id, method_id, method_title, field, text,
             action, baseline, origin)
        SELECT c.activity_id, c.method_id, COALESCE(m.title, c.method_id, ''),
               c.field, c.text, CASE WHEN c.text='' THEN 'remove' ELSE 'save' END,
               COALESCE(NULLIF(c.legacy_baseline, 'null'::jsonb), '{{}}'::jsonb), 'node'
        FROM {prefix}manual_corrections c
        LEFT JOIN {prefix}methods m ON m.id=c.method_id AND m.activity_id=c.activity_id
        ORDER BY c.id
    """)
    )
    op.drop_table("manual_corrections", schema=schema)


def downgrade():
    schema, prefix = tables()
    target = schema + "." if schema else ""
    op.create_table(
        "manual_corrections",
        sa.Column("id", sa.Text, primary_key=True),
        sa.Column("activity_id", sa.Text, nullable=False),
        sa.Column("method_id", sa.Text),
        sa.Column("field", sa.Text, nullable=False),
        sa.Column("text", sa.Text, nullable=False),
        sa.Column("source_baseline", sa.String(64), nullable=False),
        sa.Column("result_baseline", sa.String(64), nullable=False),
        sa.Column("needs_review", sa.Boolean, nullable=False),
        sa.Column("legacy_baseline", JSONB),
        sa.ForeignKeyConstraint(["activity_id"], [target + "activities.id"]),
        sa.ForeignKeyConstraint(
            ["method_id", "activity_id"],
            [target + "methods.id", target + "methods.activity_id"],
        ),
        schema=schema,
    )
    op.execute(
        sa.text(f"""
        INSERT INTO {prefix}manual_corrections
          (id, activity_id, method_id, field, text, source_baseline,
           result_baseline, needs_review, legacy_baseline)
        SELECT 'version-' || c.id::text, c.activity_id, c.method_id, c.field,
               c.text, a.source_fingerprint, a.result_fingerprint, true, c.baseline
        FROM (
            SELECT DISTINCT ON (activity_id, method_id, field) *
            FROM {prefix}correction_versions
            ORDER BY activity_id, method_id, field, id DESC
        ) c JOIN {prefix}activities a ON a.id=c.activity_id
    """)
    )
    op.drop_table("correction_versions", schema=schema)
