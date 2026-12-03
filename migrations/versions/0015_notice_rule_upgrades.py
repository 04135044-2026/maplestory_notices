"""Allow initial v2 choices and immutable, explicit v1-to-v2 upgrade records."""

import sqlalchemy as sa
from alembic import op

revision = "0015_notice_rule_upgrades"
down_revision = "0014_retrieval_vectors"
branch_labels = None
depends_on = None


def change_check(schema, versions):
    op.drop_constraint(
        op.f("ck_notice_rule_versions_known_rule_version"),
        "notice_rule_versions",
        type_="check",
        schema=schema,
    )
    op.create_check_constraint(
        op.f("ck_notice_rule_versions_known_rule_version"),
        "notice_rule_versions",
        f"rule_version IN ({versions})",
        schema=schema,
    )


def upgrade():
    schema = op.get_context().opts.get("version_table_schema")
    prefix = f'"{schema}".' if schema else ""
    target = schema + "." if schema else ""
    change_check(schema, "'node', 'v1', 'v2'")
    op.create_table(
        "notice_rule_upgrades",
        sa.Column("notice_id", sa.Text, primary_key=True),
        sa.Column("from_version", sa.Text, nullable=False),
        sa.Column("to_version", sa.Text, nullable=False),
        sa.Column(
            "upgraded_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.ForeignKeyConstraint(["notice_id"], [target + "notices.id"]),
        sa.CheckConstraint(
            "from_version = 'v1' AND to_version = 'v2'", name="v1_to_v2"
        ),
        schema=schema,
    )
    op.execute(
        sa.text(f"""CREATE FUNCTION {prefix}validate_notice_rule_upgrade()
        RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN
        IF (SELECT rule_version FROM {prefix}notice_rule_versions
            WHERE notice_id=NEW.notice_id) IS DISTINCT FROM 'v1' THEN
            RAISE EXCEPTION 'Only pinned v1 notices may upgrade';
        END IF;
        RETURN NEW;
        END $$""")
    )
    op.execute(
        sa.text(f"""CREATE TRIGGER notice_rule_upgrade_valid BEFORE INSERT
        ON {prefix}notice_rule_upgrades FOR EACH ROW
        EXECUTE FUNCTION {prefix}validate_notice_rule_upgrade()""")
    )
    op.execute(
        sa.text(f"""CREATE TRIGGER notice_rule_upgrade_immutable BEFORE UPDATE OR DELETE
        ON {prefix}notice_rule_upgrades FOR EACH ROW
        EXECUTE FUNCTION {prefix}keep_notice_rule_version()""")
    )


def downgrade():
    schema = op.get_context().opts.get("version_table_schema")
    prefix = f'"{schema}".' if schema else ""
    if op.get_bind().scalar(
        sa.text(f"""SELECT EXISTS(SELECT 1 FROM
        {prefix}notice_rule_versions WHERE rule_version='v2') OR
        EXISTS(SELECT 1 FROM {prefix}notice_rule_upgrades)""")
    ):
        raise ValueError("Cannot downgrade while v2 notice rule choices exist")
    op.drop_table("notice_rule_upgrades", schema=schema)
    op.execute(sa.text(f"DROP FUNCTION {prefix}validate_notice_rule_upgrade()"))
    change_check(schema, "'node', 'v1'")
