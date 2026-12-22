"""Independent recurrence anchor versions."""

import sqlalchemy as sa
from alembic import op

from app.recurrence_schema import table

revision = "0030_recurrence_anchors"
down_revision = "0029_site_summaries"
branch_labels = None
depends_on = None


def selected():
    metadata = sa.MetaData(schema=op.get_context().opts.get("version_table_schema"))
    sa.Table("activities", metadata, sa.Column("id", sa.Text, primary_key=True))
    return table(metadata)


def upgrade():
    selected().create(op.get_bind())


def downgrade():
    target = selected()
    if op.get_bind().scalar(sa.select(sa.func.count()).select_from(target)):
        raise ValueError("Preserve recurrence versions before downgrade")
    target.drop(op.get_bind())
