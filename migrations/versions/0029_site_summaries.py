"""Store website summary jobs and immutable draft output."""

import sqlalchemy as sa
from alembic import op

from app.summary_job_schema import tables

revision = "0029_site_summaries"
down_revision = "0028_calendar_exports"
branch_labels = None
depends_on = None


def upgrade():
    schema = op.get_context().opts.get("version_table_schema")
    for table in tables(sa.MetaData(schema=schema)):
        table.create(op.get_bind())


def downgrade():
    schema = op.get_context().opts.get("version_table_schema")
    selected = tables(sa.MetaData(schema=schema))
    if any(
        op.get_bind().scalar(sa.select(sa.func.count()).select_from(t))
        for t in selected
    ):
        raise ValueError("Summary jobs and drafts must be preserved before downgrade")
    for table in reversed(selected):
        table.drop(op.get_bind())
