"""Append-only personal corrections with method and field evidence baselines."""

from collections import defaultdict

from sqlalchemy import select

from app import models as m
from app.node_backup.html import fingerprint

FIELDS = {
    "eligibility": "參加資格",
    "steps": "步驟",
    "rewards": "獎勵",
    "costs": "成本",
    "probability": "機率",
    "payment": "付費條件",
    "limits": "限制",
}
ACTIONS = {"save": "儲存", "remove": "移除", "confirm": "確認仍正確", "restore": "還原"}
ORIGINS = {"web": "網頁", "node": "Node 匯入"}


def field_kind(field, is_agent):
    return (
        {"rewards": "reward", "probability": "rewardChance"}.get(field, field)
        if is_agent
        else field
    )


def edit_evidence(sources, facts, field, *, is_agent=False):
    """Hash ordered official method evidence using Node's [text, rows] projection."""
    return {
        "version": fingerprint(
            [[s["text"], s["structure"].get("rows")] for s in sources]
        ),
        "facts": [f["text"] for f in facts if f["kind"] == field_kind(field, is_agent)],
        "sources": [s["text"] for s in sources if s["text"]],
    }


def edit_changed(baseline, current):
    return not isinstance(baseline, dict) or any(
        baseline.get(key) != current.get(key) for key in ("version", "facts")
    )


def histories(versions):
    groups = defaultdict(list)
    for version in sorted(versions, key=lambda v: v["id"]):
        groups[(version["method_id"], version["field"])].append(dict(version))
    return groups


def compare_corrections(automatic, versions, baselines):
    result = dict(automatic)
    for (_, field), history in histories(versions).items():
        latest = history[-1]
        if latest["text"]:
            result[field] = {
                "text": latest["text"],
                "manual": True,
                "needs_review": edit_changed(
                    latest["baseline"], baselines.get(field, {})
                ),
            }
    return result


def append_version(
    connection,
    activity_id,
    method_id,
    field,
    action,
    text,
    baseline,
    method_title,
    *,
    origin="web",
):
    """Caller owns the serialized transaction; this function only inserts."""
    return connection.execute(
        m.correction_versions.insert()
        .values(
            activity_id=activity_id,
            method_id=method_id,
            method_title=method_title,
            field=field,
            action=action,
            text=text,
            baseline=baseline,
            origin=origin,
        )
        .returning(m.correction_versions.c.id)
    ).scalar_one()


def node_edits(backup, methods):
    """Resolve Node's hashed keys without guessing unknown method identities."""
    incoming = backup.json("manual-edits.json", {})
    known = {fingerprint([r["activity_id"], r["method_id"]]): r for r in methods}
    records, unmatched = [], 0
    for key, record in incoming.items():
        for field, edit in record.get("fields", {}).items():
            if key not in known or field not in FIELDS:
                unmatched += 1
                continue
            owner = known[key]
            records.append(
                {
                    **owner,
                    "field": field,
                    "text": edit["text"],
                    "baseline": edit.get("baseline") or {},
                }
            )
    return records, unmatched


def import_corrections(connection, backup):
    if not backup.json("manual-edits.json", {}):
        return {"added": 0, "skipped": 0}
    methods = connection.execute(
        select(
            m.methods.c.activity_id,
            m.methods.c.id.label("method_id"),
            m.methods.c.title.label("method_title"),
        )
    ).mappings()
    records, skipped = node_edits(backup, methods)
    existing = set(
        connection.execute(
            select(
                m.correction_versions.c.activity_id,
                m.correction_versions.c.method_id,
                m.correction_versions.c.field,
            )
        ).tuples()
    )
    added = 0
    for record in records:
        key = (record["activity_id"], record["method_id"], record["field"])
        if key in existing:
            skipped += 1
            continue
        append_version(
            connection,
            **record,
            action="save" if record["text"] else "remove",
            origin="node",
        )
        existing.add(key)
        added += 1
    return {"added": added, "skipped": skipped}
