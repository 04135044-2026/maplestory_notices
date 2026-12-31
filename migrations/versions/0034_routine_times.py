"""Precomputed routine evidence and versioned maintainer choices."""

import sqlalchemy as sa
from alembic import op

from app.routine_schema import tables

revision = "0034_routine_times"
down_revision = "0033_infographic_storage"
branch_labels = None
depends_on = None


def selected():
    metadata = sa.MetaData(schema=op.get_context().opts.get("version_table_schema"))
    sa.Table("activities", metadata, sa.Column("id", sa.Text, primary_key=True))
    return tables(metadata)


def upgrade():
    for table in selected():
        table.create(op.get_bind())


def downgrade():
    matches, choices = selected()
    if op.get_bind().scalar(sa.select(sa.exists().select_from(choices))):
        raise ValueError("Preserve routine choices before downgrade")
    choices.drop(op.get_bind())
    matches.drop(op.get_bind())
