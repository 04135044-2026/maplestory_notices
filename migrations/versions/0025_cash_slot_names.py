"""Equipment names imported from the maintainer's WZ XML export."""

import sqlalchemy as sa
from alembic import op

from app.cash_slot_schema import reference_table

revision = "0025_cash_slot_names"
down_revision = "0024_reward_class_jobs"
branch_labels = None
depends_on = None


def upgrade():
    schema = op.get_context().opts.get("version_table_schema")
    reference_table(sa.MetaData(schema=schema)).create(op.get_bind())


def downgrade():
    schema = op.get_context().opts.get("version_table_schema")
    reference_table(sa.MetaData(schema=schema)).drop(op.get_bind())
