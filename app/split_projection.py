"""Selective split projection with immutable summary provenance preservation."""

import hashlib
import json
from copy import deepcopy
from datetime import UTC, date, datetime
from urllib.parse import urlsplit

from sqlalchemy import select

from app import models as m
from app.node_backup.html import fingerprint


def retired_item(prior, notice):
    """Keep the historical activity address with an empty current projection."""
    return {
        "id": prior["id"],
        "title": prior["title"],
        "pageTitle": notice["title"],
        "officialUrl": notice["url"],
        "template": "manual-v1",
        "sources": [],
        "local": [],
        "images": [],
        "sharedImages": [],
        "methods": [],
        "dates": None,
    }


def current_rows(connection, nid):
    return [
        dict(r)
        for r in connection.execute(
            select(
                m.activities,
                m.activity_versions.c.id.label("version_id"),
                m.activity_versions.c.payload,
                m.activity_versions.c.note_context,
                m.activity_versions.c.watch_context,
                m.activity_versions.c.image_context,
            )
            .join(
                m.activity_versions,
                (m.activity_versions.c.activity_id == m.activities.c.id)
                & (m.activity_versions.c.snapshot_id == m.activities.c.snapshot_id)
                & (
                    m.activity_versions.c.source_fingerprint
                    == m.activities.c.source_fingerprint
                )
                & (
                    m.activity_versions.c.result_fingerprint
                    == m.activities.c.result_fingerprint
                ),
            )
            .where(m.activities.c.notice_id == nid)
        ).mappings()
    ]


def affected_activities(previous, entries, old, proposed):
    def methods(values):
        return {e["methods"][0]["id"]: e for e in values}

    before, after = methods(previous), methods(entries)
    changed = {
        mid for mid in before.keys() | after.keys() if before.get(mid) != after.get(mid)
    }
    affected = {
        entry["id"]
        for mid in changed
        for entry in (before.get(mid), after.get(mid))
        if entry
    }
    # The old and new owners include automatic methods with no manual entry yet.
    affected.update(
        a["id"] for a in old if changed.intersection(a["payload"]["method_ids"])
    )
    affected.update(
        a["id"] for a in proposed if any(c["id"] in changed for c in a["methods"])
    )
    return {aid for aid in affected if not aid.startswith("agent-")}


def _digest(value):
    def encode(item):
        if isinstance(item, datetime):
            return item.astimezone(UTC).isoformat()
        if isinstance(item, date):
            return item.isoformat()
        raise TypeError(type(item).__name__)

    return hashlib.sha256(
        json.dumps(
            value,
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
            default=encode,
        ).encode()
    ).hexdigest()


def _content(row):
    return {k: v for k, v in row.items() if k not in {"id", "activity_version_id"}}


def _put(rows, name, row):
    table = m.metadata.tables[name]
    rows[name][tuple(row[c.name] for c in table.primary_key.columns)] = row


def _seal(rows, version):
    """Identity depends on final data, never on the version being copied."""
    aid, draft = version["activity_id"], version["id"]
    facts = [r for r in rows["facts"].values() if r["activity_id"] == aid]
    rewards = [r for r in rows["rewards"].values() if r["activity_id"] == aid]
    periods = [r for r in rows["periods"].values() if r["activity_id"] == aid]
    reward_keys = {r["id"]: _content(r) for r in rewards}
    period_content = [
        {**_content(r), "reward_id": reward_keys.get(r["reward_id"])} for r in periods
    ]
    signature = [
        version["result_fingerprint"],
        sorted(_digest(_content(r)) for r in facts),
        sorted(_digest(_content(r)) for r in rewards),
        sorted(_digest(r) for r in period_content),
    ]
    result_fp = _digest(signature)
    vid = fingerprint(
        [aid, version["snapshot_id"], version["source_fingerprint"], result_fp]
    )
    for row in rows["activities"].values():
        if row["id"] == aid:
            row["result_fingerprint"] = result_fp
    version["id"], version["result_fingerprint"] = vid, result_fp
    version["payload"]["result_fingerprint"] = result_fp
    reward_ids = {r["id"]: _digest(["split-reward", vid, _content(r)]) for r in rewards}
    order = {fid: i for i, fid in enumerate(version["note_context"]["fact_order"])}
    facts.sort(key=lambda r: (order.get(r["id"], len(order)), _digest(_content(r))))
    fact_ids = {
        r["id"]: _digest(["split-fact", vid, i, _content(r)])
        for i, r in enumerate(facts)
    }
    version["note_context"]["fact_order"] = [fact_ids[r["id"]] for r in facts]
    for name in ("activity_blocks", "method_blocks", "facts", "rewards", "periods"):
        values = list(rows[name].values())
        rows[name] = {}
        for row in values:
            if row["activity_version_id"] == draft:
                row["activity_version_id"] = vid
                if name == "facts":
                    row["id"] = fact_ids[row["id"]]
                elif name == "rewards":
                    row["id"] = reward_ids[row["id"]]
                elif name == "periods":
                    row["reward_id"] = reward_ids.get(row["reward_id"])
                    row["id"] = _digest(["split-period", vid, _content(row)])
            _put(rows, name, row)


def preserve_method_data(connection, rows, old, *, table_rewards=True):
    """Copy unchanged methods' facts with their original runs and evidence."""
    versions = {r["activity_id"]: r for r in rows["activity_versions"].values()}
    previous = {r["id"]: r for r in old if r["id"] in versions}
    vids = [r["version_id"] for r in previous.values()]
    methods = {r["id"]: r for r in connection.execute(select(m.methods)).mappings()}
    history = {
        name: [
            dict(r)
            for r in connection.execute(
                select(m.metadata.tables[name]).where(
                    m.metadata.tables[name].c.activity_version_id.in_(vids)
                )
            ).mappings()
        ]
        for name in ("activity_blocks", "method_blocks", "facts", "rewards", "periods")
    }
    # org-v2 summaries keep their own input binding, never enter official hashes.
    from app.summary_store import available

    if available(connection):
        summary_runs = set(connection.scalars(select(m.method_summaries.c.run_id)))
        history["facts"] = [
            r for r in history["facts"] if r["run_id"] not in summary_runs
        ]
    preserved = 0
    for aid, version in versions.items():
        prior = previous.get(aid)
        keep = set()
        if prior and prior["snapshot_id"] == version["snapshot_id"]:
            old_blocks = {
                r["source_id"]: r
                for r in history["activity_blocks"]
                if r["activity_version_id"] == prior["version_id"]
            }
            new_blocks = {
                r["source_id"]: r
                for r in rows["activity_blocks"].values()
                if r["activity_id"] == aid
            }
            for mid in version["payload"]["method_ids"]:
                current = rows["methods"].get((mid,))
                old_method = methods.get(mid)
                if (
                    not current
                    or not old_method
                    or mid not in prior["payload"]["method_ids"]
                    or current["title"] != old_method["title"]
                ):
                    continue
                before = {
                    (r["source_id"], r["role"], old_blocks[r["source_id"]]["block_id"])
                    for r in history["method_blocks"]
                    if r["activity_version_id"] == prior["version_id"]
                    and r["method_id"] == mid
                }
                after = {
                    (r["source_id"], r["role"], new_blocks[r["source_id"]]["block_id"])
                    for r in rows["method_blocks"].values()
                    if r["activity_id"] == aid and r["method_id"] == mid
                }
                if before == after:
                    keep.add(mid)
            for name in ("facts", "rewards", "periods"):
                rows[name] = {
                    key: r
                    for key, r in rows[name].items()
                    if not (r["activity_id"] == aid and r["method_id"] in keep)
                }
                for original in history[name]:
                    if (
                        original["activity_version_id"] != prior["version_id"]
                        or original["method_id"] not in keep
                    ):
                        continue
                    row = {**deepcopy(original), "activity_version_id": version["id"]}
                    sid = row.get("source_id")
                    if sid:
                        evidence = old_blocks[sid]
                        if (
                            sid in new_blocks
                            and new_blocks[sid]["block_id"] != evidence["block_id"]
                        ):
                            raise ValueError("Unchanged method evidence has changed")
                        _put(
                            rows,
                            "activity_blocks",
                            {**evidence, "activity_version_id": version["id"]},
                        )
                    _put(rows, name, row)
                    preserved += name == "facts"
            version["note_context"]["fact_order"] = [
                fid
                for fid in prior["note_context"]["fact_order"]
                if any(
                    r["id"] == fid and r["method_id"] in keep for r in history["facts"]
                )
            ]
            for mid in keep:
                version["note_context"]["period_sources"][mid] = deepcopy(
                    prior["note_context"]["period_sources"][mid]
                )
                old_images = (prior["image_context"] or {}).get("method_images", {})
                if mid in old_images:
                    version["image_context"]["method_images"][mid] = deepcopy(
                        old_images[mid]
                    )
            version["watch_context"] = [
                w
                for w in version["watch_context"]
                if urlsplit(w["url"]).fragment not in keep
            ] + [
                deepcopy(w)
                for w in prior["watch_context"] or []
                if urlsplit(w["url"]).fragment in keep
            ]
    if table_rewards:
        from app.reward_table_rows import enrich_rows

        # Seal the same normalized rewards that the common writer will persist.
        # Otherwise the first split hashes heuristics and a replay hashes strict
        # table rows, changing the version despite identical source and edits.
        enriched, _ = enrich_rows(connection, rows)
        rows.clear()
        rows.update(enriched)
        versions = {r["activity_id"]: r for r in rows["activity_versions"].values()}
    for version in versions.values():
        _seal(rows, version)
    rows["activity_versions"] = {(r["id"],): r for r in versions.values()}
    return preserved
