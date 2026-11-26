"""Pin each announcement to its original rule generation without rewriting it."""

import sqlalchemy as sa
from alembic import op

revision = "0013_notice_rules"
down_revision = "0012_manual_splits"
branch_labels = None
depends_on = None


def upgrade():
    schema = op.get_context().opts.get("version_table_schema")
    prefix = f'"{schema}".' if schema else ""
    target = schema + "." if schema else ""
    op.create_table(
        "notice_rule_versions",
        sa.Column("notice_id", sa.Text, primary_key=True),
        sa.Column("rule_version", sa.Text, nullable=False),
        sa.ForeignKeyConstraint(["notice_id"], [target + "notices.id"]),
        sa.CheckConstraint("rule_version IN ('node', 'v1')", name="known_rule_version"),
        schema=schema,
    )
    op.execute(
        sa.text(
            f"INSERT INTO {prefix}notice_rule_versions "
            f"SELECT id, 'node' FROM {prefix}notices"
        )
    )
    op.execute(
        sa.text(f"""CREATE FUNCTION {prefix}keep_notice_rule_version() RETURNS trigger
        LANGUAGE plpgsql AS $$ BEGIN
        RAISE EXCEPTION 'Notice rule versions are immutable'; END $$""")
    )
    op.execute(
        sa.text(f"""CREATE TRIGGER notice_rule_version_immutable BEFORE UPDATE OR DELETE
        ON {prefix}notice_rule_versions FOR EACH ROW
        EXECUTE FUNCTION {prefix}keep_notice_rule_version()""")
    )


def downgrade():
    schema = op.get_context().opts.get("version_table_schema")
    prefix = f'"{schema}".' if schema else ""
    if op.get_bind().scalar(
        sa.text(
            f"SELECT EXISTS(SELECT 1 FROM {prefix}notice_rule_versions "
            "WHERE rule_version='v1')"
        )
    ):
        raise ValueError("Cannot downgrade while v1 notice rule choices exist")
    op.drop_table("notice_rule_versions", schema=schema)
    op.execute(sa.text(f"DROP FUNCTION {prefix}keep_notice_rule_version()"))
