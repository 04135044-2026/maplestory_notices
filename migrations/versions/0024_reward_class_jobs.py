"""Durable single-batch reward classification jobs for the private page."""

import sqlalchemy as sa
from alembic import op

from app.reward_class_schema import job_table

revision = "0024_reward_class_jobs"
down_revision = "0023_reward_classes"
branch_labels = None
depends_on = None


def upgrade():
    schema = op.get_context().opts.get("version_table_schema")
    job_table(sa.MetaData(schema=schema)).create(op.get_bind())


def downgrade():
    schema = op.get_context().opts.get("version_table_schema")
    table = job_table(sa.MetaData(schema=schema))
    if op.get_bind().scalar(sa.select(sa.func.count()).select_from(table)):
        raise ValueError("Classification job records must be preserved")
    table.drop(op.get_bind())
