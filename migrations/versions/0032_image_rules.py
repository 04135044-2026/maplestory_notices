"""Add independent image rule history; existing image tables remain compatible."""

import sqlalchemy as sa
from alembic import op

from app.image_rules import INITIAL, rule_table

revision = "0032_image_rules"
down_revision = "0031_image_drafts"
branch_labels = None
depends_on = None


def selected():
    return rule_table(
        sa.MetaData(schema=op.get_context().opts.get("version_table_schema"))
    )


def upgrade():
    table = selected()
    table.create(op.get_bind())
    op.get_bind().execute(table.insert().values(rules=INITIAL))


def downgrade():
    table = selected()
    if op.get_bind().scalar(sa.select(sa.func.count()).select_from(table)) > 1:
        raise ValueError("Preserve image rule history before downgrade")
    table.drop(op.get_bind())
