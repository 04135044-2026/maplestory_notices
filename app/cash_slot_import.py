"""Transactional replacement of the WZ equipment-name reference."""

import argparse
import hashlib
import json
import re
import xml.etree.ElementTree as ET
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

import sqlalchemy as sa

from app import models as m
from app.cash_slots import match_slot, name_index
from app.config import ROOT, Settings, postgres_url
from app.db import create_database
from app.notice_jobs import write_lock
from app.search_terms import normalize_name
from app.term_store import load_terms

FOLDERS = dict(
    Cap="帽子",
    Coat="上衣",
    Pants="褲子",
    Longcoat="套服",
    Shoes="鞋子",
    Glove="手套",
    Cape="披風",
    Weapon="武器",
    Shield="盾",
)
METHODS = ("exact", "suffix", "set", "ambiguous", "unknown")


def parse_export(path):
    raw = Path(path).read_bytes()
    root = ET.fromstring(raw)
    if root.tag != "dir" or root.get("name") != "Eqp.img":
        raise ValueError("Expected the String Eqp.img XML export")
    equipment = root.find("./dir[@name='Eqp']")
    if equipment is None:
        raise ValueError("Missing Eqp folder")
    rows = {}
    for folder in equipment.findall("dir"):
        group = folder.get("name")
        if group not in FOLDERS and group != "Accessory":
            continue
        for item in folder.findall("dir"):
            item_id = item.get("name", "")
            label = item.find("./string[@name='name']")
            if label is None:
                continue
            if not item_id.isascii() or not item_id.isdecimal():
                raise ValueError("Invalid equipment entry")
            name = normalize_name(label.get("value", ""))
            if not name:
                # The real export contains unnamed placeholders, not matchable items.
                continue
            # XML may include a leading zero; retain that ID in storage.
            prefix = str(int(item_id))[:3]
            slot = (
                {"101": "臉飾", "102": "眼飾", "103": "耳環"}.get(prefix, "其他飾品")
                if group == "Accessory"
                else FOLDERS[group]
            )
            row = dict(normalized_name=name, item_id=item_id, slot=slot)
            if item_id in rows and rows[item_id] != row:
                raise ValueError("Conflicting equipment ID")
            rows[item_id] = row
    if not rows:
        raise ValueError("Equipment export contains no supported names")
    return sorted(rows.values(), key=lambda r: r["item_id"]), hashlib.sha256(
        raw
    ).hexdigest()


def import_export(connection, path, *, now=None):
    """Caller owns the transaction; a savepoint also protects caught SQL errors."""
    rows, batch = parse_export(path)
    now = now or datetime.now(UTC)
    if now.tzinfo is None:
        raise ValueError("Import requires a timezone-aware timestamp")
    with connection.begin_nested():
        write_lock(connection)
        connection.execute(m.cash_slot_names.delete())
        for offset in range(0, len(rows), 500):
            connection.execute(
                m.cash_slot_names.insert(),
                [
                    dict(r, batch=batch, imported_at=now)
                    for r in rows[offset : offset + 500]
                ],
            )
        terms = load_terms(connection)
        names = sorted(
            {
                r["name"]
                for r in connection.execute(sa.select(m.rewards)).mappings()
                if terms.classify(r["name"], r["category"])["fine"] == "點裝"
            }
        )
        index = name_index(rows)
        matches = [dict(name=n, **match_slot(n, index)) for n in names]
        counts = Counter(r["method"] for r in matches)
        summary = dict(
            batch=batch,
            imported=len(rows),
            by_slot=dict(sorted(Counter(r["slot"] for r in rows).items())),
            cash_names=len(names),
            matches={method: counts[method] for method in METHODS},
            unmatched=[r["name"] for r in matches if r["method"] == "unknown"],
            ambiguous=[r["name"] for r in matches if r["method"] == "ambiguous"],
            results=matches,
        )
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--xml", type=Path, default=ROOT / "data/wz/String.Eqp.img.xml")
    parser.add_argument("--database", choices=("maple_test", "maple_py"), required=True)
    parser.add_argument("--schema")
    args = parser.parse_args()
    if args.database == "maple_test":
        if not re.fullmatch(r"py_test_[0-9a-f]{32}", args.schema or ""):
            parser.error("maple_test requires a private --schema py_test_<32 hex>")
    elif args.schema:
        parser.error("--schema is only supported for maple_test")
    settings = Settings()
    if args.database == "maple_py" and settings.maple_py_read_only:
        raise ValueError("Website is read-only")
    database = create_database(
        postgres_url(getattr(settings, args.database + "_database_url"), args.database)
    )
    if database.engine is None:
        raise ValueError("Configure the selected database URL")
    try:
        with database.engine.begin() as connection:
            if connection.scalar(sa.text("SELECT current_database()")) != args.database:
                raise ValueError("Database mismatch")
            if args.schema:
                connection = connection.execution_options(
                    schema_translate_map={None: args.schema}
                )
            summary = import_export(connection, args.xml)
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    finally:
        database.close()


if __name__ == "__main__":
    main()
