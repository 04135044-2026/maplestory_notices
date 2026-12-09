"""Attach structured own-table rewards at the common source-write boundary."""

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
            if cells is not None and cells != block["structure"].get("cells"):
                safety = "saved_structure_mismatch"
        parsed = extract_table(block["structure"], safety=safety or False)
        entry = {
            "method_id": mid,
            "activity_id": link["activity_id"],
            "activity_version_id": vid,
            "source_id": sid,
            "block_id": block["id"],
            "role": link["role"],
            "reason": parsed["reason"],
            "rows": parsed["rows"],
            "headings": parsed["headings"],
        }
        if link["role"] != "own":
            group = shared.setdefault(
                block["id"],
                {
                    "block_id": block["id"],
                    "source_id": sid,
                    "method_ids": set(),
                    "rows": parsed["rows"],
                    "headings": parsed["headings"],
                    "reason": parsed["reason"],
                },
            )
            group["method_ids"].add(mid)
            # Legacy extraction must not write shared-table rewards for new methods.
        elif mid in protected:
            report.append({**entry, "reason": "existing_legacy_rewards", "rows": []})
            continue
        else:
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
        if link["role"] != "own":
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
    }
