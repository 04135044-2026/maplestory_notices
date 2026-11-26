"""Add owned, versioned retrieval vectors without changing existing tables."""

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector

revision = "0014_retrieval_vectors"
down_revision = "0013_notice_rules"
branch_labels = None
depends_on = None


def upgrade():
    schema = op.get_context().opts.get("version_table_schema")
    target = schema + "." if schema else ""
    op.create_table(
        "retrieval_vectors",
        sa.Column("id", sa.Text, primary_key=True),
        *[
            sa.Column(name, sa.Text, nullable=False)
            for name in (
                "method_id",
                "activity_id",
                "activity_version_id",
                "model_name",
                "model_revision",
                "composition",
            )
        ],
        sa.Column("block_id", sa.Text),
        sa.Column("text_hash", sa.String(64), nullable=False),
        sa.Column("fallback", sa.Boolean, nullable=False),
        sa.Column("document_order", sa.Integer, nullable=False),
        sa.Column("embedding", Vector(), nullable=False),
        sa.ForeignKeyConstraint(["method_id"], [target + "methods.id"]),
        sa.ForeignKeyConstraint(["block_id"], [target + "original_blocks.id"]),
        sa.ForeignKeyConstraint(
            ["method_id", "activity_version_id", "activity_id"],
            [
                target + "method_versions.method_id",
                target + "method_versions.activity_version_id",
                target + "method_versions.activity_id",
            ],
        ),
        sa.CheckConstraint("composition IN ('method', 'block')", name="composition"),
        schema=schema,
    )
    op.create_index(
        "ix_retrieval_vectors_model",
        "retrieval_vectors",
        ["model_name", "model_revision", "composition"],
        schema=schema,
    )


def downgrade():
    op.drop_table(
        "retrieval_vectors", schema=op.get_context().opts.get("version_table_schema")
    )
