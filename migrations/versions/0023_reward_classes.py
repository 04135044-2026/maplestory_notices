"""Versioned personal reward classes and model results; fine category terms."""

import sqlalchemy as sa
from alembic import op

from app.reward_class_schema import tables
from app.reward_classes import FINE_CLASSES

revision = "0023_reward_classes"
down_revision = "0022_search_terms"
branch_labels = None
depends_on = None


def upgrade():
    schema = op.get_context().opts.get("version_table_schema")
    terms = sa.Table(
        "search_category_terms",
        sa.MetaData(),
        sa.Column("category", sa.Text),
        schema=schema,
    )
    # Never silently remap an unapproved legacy category.
    unknown = sorted(
        set(op.get_bind().scalars(sa.select(terms.c.category))) - set(FINE_CLASSES)
    )
    if unknown:
        raise ValueError(
            "Unmapped category terms; maintainer decision required: "
            + ", ".join(unknown)
        )
    for table in tables(sa.MetaData(schema=schema)):
        table.create(op.get_bind())
    op.drop_constraint(
        op.f("ck_search_category_terms_known_term_category"),
        "search_category_terms",
        schema=schema,
        type_="check",
    )
    op.create_check_constraint(
        "known_term_category",
        "search_category_terms",
        "category IN (" + ",".join(repr(v) for v in FINE_CLASSES) + ")",
        schema=schema,
    )


def downgrade():
    schema = op.get_context().opts.get("version_table_schema")
    stored = tables(sa.MetaData(schema=schema))
    if any(
        op.get_bind().scalar(sa.select(sa.func.count()).select_from(table))
        for table in stored
    ):
        raise ValueError(
            "Reward classification history must be preserved; restore a backup instead"
        )
    old = (
        "'椅子','外觀','點裝','服裝','家具','帽子','勳章','背景',"
        "'皮膚','髮型','臉型','海報','旗幟','名牌','聊天戒指','機器人','特效','角色選擇畫面'"
    )
    op.drop_constraint(
        op.f("ck_search_category_terms_known_term_category"),
        "search_category_terms",
        schema=schema,
        type_="check",
    )
    op.create_check_constraint(
        "known_term_category",
        "search_category_terms",
        f"category IN ({old})",
        schema=schema,
    )
    for table in reversed(stored):
        table.drop(op.get_bind())
