"""Versioned manual cash equipment slots."""

import sqlalchemy as sa
from alembic import op

from app.cash_slot_schema import correction_table

revision = "0026_cash_slot_corrections"
down_revision = "0025_cash_slot_names"
branch_labels = None
depends_on = None


def upgrade():
    schema = op.get_context().opts.get("version_table_schema")
    correction_table(sa.MetaData(schema=schema)).create(op.get_bind())


def downgrade():
    schema = op.get_context().opts.get("version_table_schema")
    table = correction_table(sa.MetaData(schema=schema))
    if op.get_bind().scalar(sa.select(sa.func.count()).select_from(table)):
        raise ValueError("Slot history must be preserved; restore a backup instead")
    table.drop(op.get_bind())
