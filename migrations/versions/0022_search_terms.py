"""Editable literal terminology and appearance category words."""

from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

from app.term_defaults import BUILTIN_TERMS

revision = "0022_search_terms"
down_revision = "0021_notice_alerts"
branch_labels = None
depends_on = None


def upgrade():
    schema = op.get_context().opts.get("version_table_schema")

    def common():
        return [
            sa.Column("id", sa.Text, primary_key=True),
            sa.Column("term", sa.Text, nullable=False),
            sa.Column("normalized_term", sa.Text, nullable=False, unique=True),
        ]

    def flags():
        return [
            sa.Column("builtin", sa.Boolean, nullable=False, server_default=sa.false()),
            sa.Column("enabled", sa.Boolean, nullable=False, server_default=sa.true()),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        ]

    aliases = op.create_table(
        "search_aliases",
        *common(),
        sa.Column("also_find", JSONB, nullable=False),
        sa.Column("exclude_terms", JSONB, nullable=False, server_default="[]"),
        *flags(),
        sa.CheckConstraint("normalized_term <> ''", name="nonempty_alias_term"),
        sa.CheckConstraint(
            "jsonb_typeof(also_find) = 'array' AND jsonb_array_length(also_find) > 0",
            name="nonempty_alias_alternatives",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(exclude_terms) = 'array'", name="alias_exclusions_array"
        ),
        schema=schema,
    )
    op.create_table(
        "search_category_terms",
        *common(),
        sa.Column("category", sa.Text, nullable=False),
        *flags(),
        sa.CheckConstraint("normalized_term <> ''", name="nonempty_category_term"),
        sa.CheckConstraint(
            "category IN ('椅子','外觀','點裝','服裝','家具','帽子','勳章','背景',"
            "'皮膚','髮型','臉型','海報','旗幟','名牌','聊天戒指','機器人','特效','角色選擇畫面')",
            name="known_term_category",
        ),
        schema=schema,
    )
    now = datetime.now(UTC)
    op.bulk_insert(
        aliases,
        [
            {
                "id": f"builtin-{i:02}",
                "term": term,
                "normalized_term": term,
                "also_find": list(also),
                "exclude_terms": list(exclude),
                "builtin": True,
                "enabled": True,
                "created_at": now,
                "updated_at": now,
            }
            for i, (term, also, exclude) in enumerate(BUILTIN_TERMS, 1)
        ],
    )


def downgrade():
    schema = op.get_context().opts.get("version_table_schema")
    op.drop_table("search_category_terms", schema=schema)
    op.drop_table("search_aliases", schema=schema)
