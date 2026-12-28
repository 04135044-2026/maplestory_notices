"""Independent image classifications, drafts and explicit jobs."""

import sqlalchemy as sa
from alembic import op

from app.image_schema import review_tables, tables

revision = "0031_image_drafts"
down_revision = "0030_recurrence_anchors"
branch_labels = None
depends_on = None


def selected():
    metadata = sa.MetaData(schema=op.get_context().opts.get("version_table_schema"))
    return (*tables(metadata), *review_tables(metadata))


def upgrade():
    for table in selected():
        table.create(op.get_bind())


def downgrade():
    targets = selected()
    if any(
        op.get_bind().scalar(sa.select(sa.func.count()).select_from(t)) for t in targets
    ):
        raise ValueError("Preserve image drafts and jobs before downgrade")
    for table in reversed(targets):
        table.drop(op.get_bind())
