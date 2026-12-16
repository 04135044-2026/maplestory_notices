"""External equipment-name reference, shared with migration 0025."""

import sqlalchemy as sa

SLOTS = (
    "帽子",
    "上衣",
    "褲子",
    "套服",
    "鞋子",
    "手套",
    "披風",
    "武器",
    "盾",
    "臉飾",
    "眼飾",
    "耳環",
    "其他飾品",
)


def reference_table(metadata):
    return sa.Table(
        "cash_slot_names",
        metadata,
        sa.Column("normalized_name", sa.Text, nullable=False),
        sa.Column("item_id", sa.Text, primary_key=True),
        sa.Column("slot", sa.Text, nullable=False),
        sa.Column("batch", sa.Text, nullable=False),
        sa.Column("imported_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("normalized_name <> ''", name="nonempty_cash_name"),
        sa.CheckConstraint("item_id ~ '^[0-9]+$'", name="numeric_cash_item_id"),
        sa.CheckConstraint(
            "slot IN (" + ",".join(repr(s) for s in SLOTS) + ")",
            name="known_cash_slot",
        ),
        sa.Index("ix_cash_slot_names_name", "normalized_name"),
    )


def correction_table(metadata):
    return sa.Table(
        "cash_slot_corrections",
        metadata,
        sa.Column("normalized_name", sa.Text, primary_key=True),
        sa.Column("version", sa.Integer, primary_key=True),
        sa.Column("slot", sa.Text),
        sa.Column("cleared", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("normalized_name <> ''", name="nonempty_slot_name"),
        sa.CheckConstraint("version > 0", name="positive_slot_version"),
        sa.CheckConstraint(
            "(cleared AND slot IS NULL) OR (NOT cleared AND slot IS NOT NULL)",
            name="slot_or_clear",
        ),
        sa.CheckConstraint(
            "slot IN (" + ",".join(repr(s) for s in (*SLOTS, "套組")) + ")",
            name="known_manual_slot",
        ),
    )
