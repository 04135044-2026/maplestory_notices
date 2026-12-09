"""Attach structured own-table rewards at the common source-write boundary."""

from collections import defaultdict
from copy import deepcopy
from urllib.parse import urlsplit

import sqlalchemy as sa

from app import models as m
from app.node_backup.html import fingerprint, original_blocks, review_blocks
from app.reward_tables import RULE, extract_table
from app.search_terms import reward_type
from app.watch import watch_key


def safety_checks(snapshots):
    checks = {}
    for snapshot in snapshots.values():
        html = bytes(snapshot["html"]).decode("utf-8")
        reviews = [(n, b) for n, b in review_blocks(html)[1] if n.name == "table"]
        originals = [b for b in original_blocks(html, "") if "table" in b]
        for node, block in reviews:
            reason = (
                "image_cell"
                if node.find("img")
                else "nested_table"
                if node.find("table")
                else None
            )
            checks[(snapshot["id"], block["id"])] = (block.get("cells"), reason)
        if len(originals) == len(reviews):
            for original, (node, _) in zip(originals, reviews, strict=True):
                checks[(snapshot["id"], original["id"])] = (
                    None,
                    "image_cell"
                    if node.find("img")
                    else "nested_table"
                    if node.find("table")
                    else None,
                )
    return checks


def enrich_rows(connection, source_rows):
    """Preserve any historical unmarked rewards, including all Node rewards."""
    rows = deepcopy(source_rows)
    blocks = {r["id"]: r for r in rows.get("original_blocks", {}).values()}
    links = rows.get("activity_blocks", {}).values()
    available = {
        (r["activity_version_id"], r["source_id"]): blocks[r["block_id"]]
        for r in links
        if r["block_id"] in blocks
    }
    methods = list(rows.get("method_blocks", {}).values())
    mids = {r["method_id"] for r in methods}
    if not mids:
        return rows, {"methods": [], "shared": []}
    protected = {
        r.method_id
        for r in connection.execute(
            sa.select(m.rewards.c.method_id, m.rewards.c.search_context).where(
                m.rewards.c.method_id.in_(mids)
            )
        )
        if (r.search_context or {}).get("table_rule") != RULE
    }
    checks = safety_checks(rows.get("source_snapshots", {}))
    table_methods = defaultdict(set)
    if any(link["role"] != "own" for link in methods):
        # Include current methods outside a selective manual-split projection.
        current = (
            m.method_blocks.join(
                m.activity_blocks,
                (
                    m.method_blocks.c.activity_version_id
                    == m.activity_blocks.c.activity_version_id
                )
                & (m.method_blocks.c.activity_id == m.activity_blocks.c.activity_id)
                & (m.method_blocks.c.source_id == m.activity_blocks.c.source_id),
            )
            .join(
                m.activity_versions,
                m.activity_versions.c.id == m.method_blocks.c.activity_version_id,
            )
            .join(
                m.activities,
                (m.activities.c.id == m.activity_versions.c.activity_id)
                & (m.activities.c.snapshot_id == m.activity_versions.c.snapshot_id)
                & (
                    m.activities.c.source_fingerprint
                    == m.activity_versions.c.source_fingerprint
                )
                & (
                    m.activities.c.result_fingerprint
                    == m.activity_versions.c.result_fingerprint
                ),
            )
        )
        incoming = {
            r["activity_id"] for r in rows.get("activity_versions", {}).values()
        }
        for block_id, method_id in connection.execute(
            sa.select(m.activity_blocks.c.block_id, m.method_blocks.c.method_id)
            .select_from(current)
            .where(
                m.activity_blocks.c.block_id.in_({b["id"] for b in available.values()}),
                m.method_blocks.c.activity_id.not_in(incoming),
            )
        ):
            table_methods[block_id].add(method_id)
    for link in methods:
        block = available.get((link["activity_version_id"], link["source_id"]))
        if block and block["kind"] == "table":
            table_methods[block["id"]].add(link["method_id"])
    report, shared = [], {}
    versions = {r["id"]: r for r in rows.get("activity_versions", {}).values()}
    changed = set()
    for link in methods:
        mid, vid, sid = (
            link["method_id"],
            link["activity_version_id"],
            link["source_id"],
        )
        block = available.get((vid, sid))
        if not block or block["kind"] != "table":
            continue
        check = checks.get((block["snapshot_id"], sid))
        safety = "missing_safety_evidence"
        if check is not None:
            cells, safety = check
            if (
                "table" not in block["structure"]
                and cells is not None
                and cells != block["structure"].get("cells")
            ):
                safety = "saved_structure_mismatch"
        parsed = extract_table(block["structure"], safety=safety or False)
        effective_own = link["role"] == "own" or len(table_methods[block["id"]]) == 1
        entry = {
            "method_id": mid,
            "activity_id": link["activity_id"],
            "activity_version_id": vid,
            "source_id": sid,
            "block_id": block["id"],
            "role": link["role"],
            "effective_role": "own" if effective_own else "report_only",
            "reason": parsed["reason"],
            "rows": parsed["rows"],
            "headings": parsed["headings"],
            "skipped_placeholder_cells": parsed["skipped_placeholder_cells"],
        }
        if link["role"] != "own":
            shared.setdefault(
                block["id"],
                {
                    "block_id": block["id"],
                    "source_id": sid,
                    "method_ids": table_methods[block["id"]],
                    "treatment": "own" if effective_own else "report_only",
                    "rows": parsed["rows"],
                    "headings": parsed["headings"],
                    "skipped_placeholder_cells": parsed["skipped_placeholder_cells"],
                    "reason": parsed["reason"],
                },
            )
        if effective_own and mid in protected:
            report.append({**entry, "reason": "existing_legacy_rewards", "rows": []})
            continue
        if effective_own:
            report.append(entry)
        if mid in protected:
            continue
        changed.add((vid, mid))
        # Discard only this table's old heuristic output before adding strict rows.
        removed = {
            r["id"]
            for r in rows.get("rewards", {}).values()
            if r["activity_version_id"] == vid
            and r["method_id"] == mid
            and r["source_id"] == sid
        }
        rows["rewards"] = {
            k: r for k, r in rows.get("rewards", {}).items() if r["id"] not in removed
        }
        rows["periods"] = {
            k: r
            for k, r in rows.get("periods", {}).items()
            if r["reward_id"] not in removed
        }
        if not effective_own:
            continue
        for item in parsed["rows"]:
            identity = fingerprint([RULE, vid, mid, sid, item])
            row = {
                k: link[k]
                for k in (
                    "activity_id",
                    "activity_version_id",
                    "snapshot_id",
                    "method_id",
                    "source_id",
                )
            }
            row.update(
                id=identity,
                name=item["name"],
                category=None,
                quantity=item["quantity"],
                condition=item["condition"],
                group_name=item["group_name"],
                search_context={
                    "table_rule": RULE,
                    "order": item["row"],
                    "type": reward_type(item["name"]),
                    "possible": False,
                },
            )
            rows["rewards"][(identity,)] = row
            claim = next(
                (
                    p
                    for p in rows.get("periods", {}).values()
                    if p["activity_version_id"] == vid
                    and p["method_id"] == mid
                    and p["reward_id"] is None
                    and p["kind"] == "claim"
                ),
                None,
            )
            if claim:
                period = {
                    **claim,
                    "id": fingerprint([RULE, identity, claim["id"]]),
                    "reward_id": identity,
                }
                rows["periods"][(period["id"],)] = period
    for vid, mid in sorted(changed):
        version = versions[vid]
        version["watch_context"] = [
            w
            for w in version.get("watch_context") or []
            if not (w["kind"] == "reward" and urlsplit(w["url"]).fragment == mid)
        ]
        linked = [
            available[(vid, r["source_id"])]
            for r in methods
            if r["activity_version_id"] == vid
            and r["method_id"] == mid
            and (vid, r["source_id"]) in available
        ]
        signature = fingerprint(
            [[b["text"], b["structure"]] for b in sorted(linked, key=lambda b: b["id"])]
        )
        seen = set()
        for reward in rows["rewards"].values():
            if reward["activity_version_id"] == vid and reward["method_id"] == mid:
                key = watch_key(
                    reward["activity_id"], mid, reward["name"], reward["group_name"]
                )
                if key in seen:
                    continue
                seen.add(key)
                version["watch_context"].append(
                    {
                        "id": key,
                        "kind": "reward",
                        "label": reward["name"],
                        "version": signature,
                        "url": f"/activities/{reward['activity_id']}#{mid}",
                    }
                )
    for entry in shared.values():
        entry["method_ids"] = sorted(entry["method_ids"])
        entry["method_count"] = len(entry["method_ids"])
        entry["row_count"] = len(entry["rows"])
        entry["examples"] = entry.pop("rows")[:3]
    return rows, {
        "methods": report,
        "shared": list(shared.values()),
        "watch_versions": sorted({vid for vid, _ in changed}),
        "coverage": {
            "eligible_table_methods": len(
                set().union(*table_methods.values()) - protected
            ),
            "eligible_writable_methods": len(
                {e["method_id"] for e in report if e["method_id"] not in protected}
            ),
            "extracted_methods": len({e["method_id"] for e in report if e["rows"]}),
        },
    }
