"""Append-only manual splits and version-owned method associations."""

import json
import re
from urllib.parse import urlsplit

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0012_manual_splits"
down_revision = "0011_notice_discovery"
branch_labels = None
depends_on = None
OWNERS = ("method_blocks", "facts", "rewards", "periods", "correction_versions")


def upgrade():
    schema = op.get_context().opts.get("version_table_schema")
    prefix = f'"{schema}".' if schema else ""
    target = schema + "." if schema else ""
    conn = op.get_bind()
    for table in OWNERS:
        name = f"fk_{table}_method_id_methods"
        op.drop_constraint(name, table, type_="foreignkey", schema=schema)
        op.create_foreign_key(
            name,
            table,
            "methods",
            ["method_id"],
            ["id"],
            source_schema=schema,
            referent_schema=schema,
        )
    op.create_table(
        "method_versions",
        sa.Column("method_id", sa.Text, primary_key=True),
        sa.Column("activity_version_id", sa.Text, primary_key=True),
        sa.Column("activity_id", sa.Text, nullable=False),
        sa.Column("snapshot_id", sa.Text, nullable=False),
        sa.ForeignKeyConstraint(["method_id"], [target + "methods.id"]),
        sa.ForeignKeyConstraint(
            ["activity_version_id", "activity_id", "snapshot_id"],
            [
                target + "activity_versions.id",
                target + "activity_versions.activity_id",
                target + "activity_versions.snapshot_id",
            ],
        ),
        sa.UniqueConstraint("method_id", "activity_version_id", "activity_id"),
        schema=schema,
    )
    for table in ("method_blocks", "facts", "rewards", "periods"):
        conn.execute(
            sa.text(f"""INSERT INTO {prefix}method_versions
            (method_id,activity_version_id,activity_id,snapshot_id)
            SELECT DISTINCT method_id,activity_version_id,activity_id,snapshot_id
            FROM {prefix}{table} WHERE method_id IS NOT NULL ON CONFLICT DO NOTHING""")
        )
        op.create_foreign_key(
            f"fk_{table}_method_id_method_versions",
            table,
            "method_versions",
            ["method_id", "activity_version_id", "activity_id"],
            ["method_id", "activity_version_id", "activity_id"],
            source_schema=schema,
            referent_schema=schema,
        )
    op.create_table(
        "split_versions",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("notice_id", sa.Text, nullable=False),
        sa.Column("snapshot_id", sa.Text, nullable=False),
        sa.Column("fingerprint", sa.Text, nullable=False),
        sa.Column("entries", JSONB, nullable=False),
        sa.Column("action", sa.Text, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["notice_id"], [target + "notices.id"]),
        sa.ForeignKeyConstraint(
            ["snapshot_id", "notice_id"],
            [target + "source_snapshots.id", target + "source_snapshots.notice_id"],
        ),
        sa.CheckConstraint(
            "action IN ('add','adjust','remove','restore')", name="action"
        ),
        schema=schema,
    )
    op.create_index(
        "ix_split_versions_notice", "split_versions", ["notice_id", "id"], schema=schema
    )
    op.execute(
        sa.text(f"""CREATE FUNCTION {prefix}reject_split_rewrite() RETURNS trigger
        LANGUAGE plpgsql AS $$ BEGIN
        RAISE EXCEPTION 'Split versions are append-only'; END $$""")
    )
    op.execute(
        sa.text(f"""CREATE TRIGGER split_versions_append_only BEFORE UPDATE OR DELETE
        ON {prefix}split_versions FOR EACH ROW
        EXECUTE FUNCTION {prefix}reject_split_rewrite()""")
    )
    op.create_table(
        "imported_split_reviews",
        sa.Column("notice_id", sa.Text, primary_key=True),
        sa.Column("snapshot_id", sa.Text, nullable=False),
        sa.Column("entries", JSONB, nullable=False),
        sa.ForeignKeyConstraint(["notice_id"], [target + "notices.id"]),
        sa.ForeignKeyConstraint(
            ["snapshot_id", "notice_id"],
            [target + "source_snapshots.id", target + "source_snapshots.notice_id"],
        ),
        schema=schema,
    )
    op.create_table(
        "watch_sources",
        sa.Column("watch_id", sa.Text, primary_key=True),
        sa.Column("activity_id", sa.Text, nullable=False),
        sa.Column("method_id", sa.Text),
        sa.ForeignKeyConstraint(
            ["watch_id"], [target + "watches.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(["activity_id"], [target + "activities.id"]),
        sa.ForeignKeyConstraint(["method_id"], [target + "methods.id"]),
        schema=schema,
    )
    # Preserve all existing personal rows; add source bindings from historical contexts.
    contexts = conn.execute(
        sa.text(
            f"SELECT watch_context FROM {prefix}activity_versions "
            "WHERE watch_context IS NOT NULL"
        )
    ).scalars()
    for context in contexts:
        if not isinstance(context, list):
            continue
        for target in context:
            path = urlsplit(target["url"])
            aid, mid = path.path.rsplit("/", 1)[-1], path.fragment or None
            conn.execute(
                sa.text(f"""INSERT INTO {prefix}watch_sources
                (watch_id,activity_id,method_id)
                SELECT w.id,a.id,m.id FROM {prefix}watches w
                JOIN {prefix}activities a ON a.id=:aid
                LEFT JOIN {prefix}methods m ON m.id=:mid
                WHERE w.id=:wid AND (CAST(:mid AS text) IS NULL OR m.id IS NOT NULL)
                ON CONFLICT DO NOTHING"""),
                {"aid": aid, "mid": mid, "wid": target["id"]},
            )
    # Recover pre-existing imported manual choices without modifying their source rows.
    rows = conn.execute(
        sa.text(f"""SELECT a.notice_id,a.id AS aid,a.title,n.url,n.title AS page_title,
        a.snapshot_id,m.id AS mid,m.title AS method_title,mb.role,
        b.structure,b.source_id
        FROM {prefix}activities a JOIN {prefix}notices n ON n.id=a.notice_id
        JOIN {prefix}activity_versions v ON v.activity_id=a.id
            AND v.snapshot_id=a.snapshot_id
            AND v.source_fingerprint=a.source_fingerprint
            AND v.result_fingerprint=a.result_fingerprint
        JOIN {prefix}method_blocks mb ON mb.activity_version_id=v.id
        JOIN {prefix}methods m ON m.id=mb.method_id
        JOIN {prefix}activity_blocks ab ON ab.activity_version_id=mb.activity_version_id
            AND ab.source_id=mb.source_id
        JOIN {prefix}original_blocks b ON b.id=ab.block_id
        WHERE m.id LIKE 'manual-%' ORDER BY a.notice_id,m.id,mb.source_id""")
    ).mappings()
    groups = {}
    for row in rows:
        key = (row["notice_id"], row["snapshot_id"])
        methods = groups.setdefault(key, {})
        entry = methods.setdefault(
            row["mid"],
            {
                "id": row["aid"],
                "title": row["title"],
                "pageTitle": row["page_title"],
                "officialUrl": row["url"],
                "template": "manual-v1",
                "sources": [],
                "images": [],
                "sharedImages": [],
                "local": [],
                "dates": None,
                "methods": [
                    {
                        "id": row["mid"],
                        "title": row["method_title"],
                        "kind": "method",
                        "sourceIds": [],
                        "sharedSourceIds": [],
                        "images": [],
                    }
                ],
            },
        )
        block = {
            **row["structure"],
            "scope": "人工確認取得方法" if row["role"] == "own" else "人工確認共用條件",
        }
        entry["sources"].append(block)
        entry["images"].extend(block.get("images", []))
        entry["methods"][0]["images"].extend(block.get("images", []))
        entry["methods"][0][
            "sourceIds" if row["role"] == "own" else "sharedSourceIds"
        ].append(row["source_id"])
        if row["role"] != "own":
            entry["local"].append(block)
            entry["sharedImages"].extend(block.get("images", []))
    for (nid, sid), methods in groups.items():
        for entry in methods.values():
            entry["sources"].sort(key=lambda b: int(b["id"][1:]))
            entry["local"] = [
                b for b in entry["sources"] if b["scope"] == "人工確認共用條件"
            ]
            entry["images"] = [
                url for b in entry["sources"] for url in b.get("images", [])
            ]
            entry["sharedImages"] = [
                url for b in entry["local"] for url in b.get("images", [])
            ]
            method = entry["methods"][0]
            method["images"] = entry["images"]
            method["sourceIds"].sort(key=lambda bid: int(bid[1:]))
            method["sharedSourceIds"].sort(key=lambda bid: int(bid[1:]))
            eligibility = next(
                (
                    b
                    for b in entry["sources"]
                    if re.match(r"^(參加條件|活動資格)[：:]", b["text"])
                ),
                None,
            )
            if eligibility:
                entry["eligibility"] = eligibility
        conn.execute(
            sa.text(f"""INSERT INTO {prefix}imported_split_reviews
            (notice_id,snapshot_id,entries)
            VALUES(:nid,:sid,CAST(:entries AS jsonb)) ON CONFLICT DO NOTHING"""),
            {
                "nid": nid,
                "sid": sid,
                "entries": json.dumps(list(methods.values()), ensure_ascii=False),
            },
        )


def downgrade():
    schema = op.get_context().opts.get("version_table_schema")
    prefix = f'"{schema}".' if schema else ""
    conn = op.get_bind()
    for table in OWNERS:
        if conn.scalar(
            sa.text(f"""SELECT count(*) FROM {prefix}{table} t JOIN {prefix}methods m
            ON m.id=t.method_id WHERE t.activity_id<>m.activity_id""")
        ):
            raise ValueError(
                "Cannot downgrade after method ownership changed; "
                "historical ownership must be preserved"
            )
    for table in ("method_blocks", "facts", "rewards", "periods"):
        op.drop_constraint(
            f"fk_{table}_method_id_method_versions",
            table,
            type_="foreignkey",
            schema=schema,
        )
    op.drop_table("method_versions", schema=schema)
    op.drop_table("watch_sources", schema=schema)
    op.drop_table("imported_split_reviews", schema=schema)
    op.drop_table("split_versions", schema=schema)
    op.execute(sa.text(f"DROP FUNCTION {prefix}reject_split_rewrite()"))
    for table in OWNERS:
        name = f"fk_{table}_method_id_methods"
        op.drop_constraint(name, table, type_="foreignkey", schema=schema)
        op.create_foreign_key(
            name,
            table,
            "methods",
            ["method_id", "activity_id"],
            ["id", "activity_id"],
            source_schema=schema,
            referent_schema=schema,
        )
