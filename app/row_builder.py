"""Build relational rows from in-memory sources, without I/O or a clock."""

import hashlib
import re
from datetime import UTC, date, datetime

from app import models as m
from app.node_backup.html import (
    clean,
    fingerprint,
    merge_manual,
    original_blocks,
    review_blocks,
    unique,
)
from app.node_backup.notes import note_context
from app.node_backup.rewards import activity_rewards
from app.periods import activity_state, timeline
from app.watch import watch_context


def timestamp(value):
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return result if result.tzinfo else None
    except (ValueError, AttributeError):
        return None


def urls_in(value):
    if isinstance(value, dict):
        if value.get("image"):
            yield value["image"]
        yield from value.get("images", [])
        for key, nested in value.items():
            if key not in {"image", "images"}:
                yield from urls_in(nested)
    elif isinstance(value, list):
        for nested in value:
            yield from urls_in(nested)


def append_periods(
    put, aid, sid, vid, available, period_data, method_id=None, reward_id=None
):
    for kind in ["participation", "claim", "opening", "effect"]:
        value = period_data.get(kind, {})
        source_id = (value.get("source") or {}).get("id")
        if source_id not in available:
            source_id = None
        safe_value = {k: v for k, v in value.items() if k != "source"}
        if "phases" in safe_value:
            safe_value["phases"] = [
                {k: v for k, v in p.items() if k != "source"}
                for p in safe_value["phases"]
            ]
        safe_value["source_id"] = source_id
        points = {side: value.get(side, {}) for side in ["start", "end"]}
        exact = {
            side: datetime.fromtimestamp(point["exact"] / 1000, UTC)
            if point.get("exact") is not None
            else None
            for side, point in points.items()
        }
        put(
            m.periods,
            {
                "id": fingerprint(
                    [aid, sid, vid, method_id, reward_id, kind, safe_value]
                ),
                "activity_version_id": vid,
                "activity_id": aid,
                "method_id": method_id,
                "reward_id": reward_id,
                "snapshot_id": sid,
                "source_id": source_id,
                "source_present": bool(value.get("source")),
                "search_context": {
                    "source_text": (value.get("source") or {}).get("text", ""),
                    "phase_sources": [
                        (p.get("source") or {}).get("text", "")
                        for p in value.get("phases", [])
                    ],
                    "deferred_claim": bool(period_data.get("deferredClaim")),
                },
                "kind": kind,
                "start_date": date.fromisoformat(points["start"]["date"])
                if points["start"].get("date")
                else None,
                "end_date": date.fromisoformat(points["end"]["date"])
                if points["end"].get("date")
                else None,
                "start_at": exact["start"],
                "end_at": exact["end"],
                "data": safe_value,
            },
        )


def build_rows(
    *,
    notices,
    snapshot_data,
    items,
    comparison_time,
    manual_splits=(),
    image_records=None,
    image_assets=None,
    analysis=None,
    summaries=None,
):
    """Return (table-keyed rows, evidence/status diagnostics) from plain data.

    notices maps IDs to notice dictionaries (id/url/title/kind, optional matches).
    snapshot_data maps stable filenames to dictionaries containing notice_id,
    html bytes and optional captured_at. items uses the split catalog item shape.
    manual_splits accepts additional catalog-shaped manual records, merged using
    the existing rule. Already reconciled inputs must leave it empty.
    image_records maps image IDs to metadata; image_assets maps SHA256 to bytes.
    analysis and summaries are optional saved model results, never model calls.
    comparison_time is supplied by the caller, never read from a system clock.
    This function neither reads files nor opens database/network connections.
    """
    entries = notices
    images = image_records or {}
    image_assets = image_assets or {}
    analysis = analysis or {}
    summaries = summaries or {}
    items = merge_manual(items, manual_splits) if manual_splits else items
    images_by_version = {r.get("version"): r for r in images.values()}
    # Discovery checks are not part of a Node source batch.
    rows = {
        name: {}
        for name in m.metadata.tables
        if name
        not in {
            "notice_registry",
            "notice_imports",
            "discovery_runs",
            "notice_jobs",
            "retrieval_vectors",
            "split_versions",
            "infographic_versions",
            "calendar_exports",
            "summary_jobs",
            "summary_drafts",
            "method_versions",
            "imported_split_reviews",
            "watch_sources",
            "notice_rule_versions",
            "notice_rule_upgrades",
            "method_summaries",
            "fact_sources",
            "hidden_notice_skips",
            "model_calls",
            "qa_questions",
            "qa_daily_usage",
            "notice_alerts",
            "notice_alert_state",
            "search_aliases",
            "search_category_terms",
            "reward_class_models",
            "reward_class_corrections",
            "reward_class_jobs",
            "cash_slot_corrections",
        }
    }
    rejected = []

    def put(table, record):
        key = tuple(record[c.name] for c in table.primary_key.columns)
        existing = rows[table.name].get(key)
        if existing is not None and existing != record:
            raise ValueError(f"Conflicting identities in {table.name}")
        rows[table.name][key] = record

    notice_for_url = {}
    for notice in entries.values():
        put(m.notices, {k: notice[k] for k in ["id", "url", "title", "kind"]})
        notice_for_url[notice["url"]] = notice["id"]
    for sha, content in image_assets.items():
        put(
            m.image_assets,
            {
                "sha256": sha,
                "content": content,
                "mime": images_by_version.get(sha, {}).get("mime"),
            },
        )
    snapshots, blocks, review = {}, {}, {}
    for name, snapshot in snapshot_data.items():
        content = snapshot["html"]
        notice_id = snapshot["notice_id"]
        sha = hashlib.sha256(content).hexdigest()
        sid = fingerprint([notice_id, name, sha])
        snapshots[name] = sid
        put(
            m.source_snapshots,
            {
                "id": sid,
                "notice_id": notice_id,
                "filename": name,
                "sha256": sha,
                "html": content,
                "captured_at": snapshot.get("captured_at"),
            },
        )
        html = content.decode("utf-8")
        url = entries[notice_id]["url"] if notice_id else ""
        originals = original_blocks(html, url)
        reviews = [b for node, b in review_blocks(html)[1]]
        blocks[name] = {b["id"]: b for b in originals + reviews}
        review[name] = reviews
    # P aliases are re-extracted from primary HTML, never trusted from saved summaries.
    for item in items:
        if item["template"].startswith("beanfun-eventad"):
            blocks[item["discoverySnapshot"]].update(
                {b["id"]: b for b in item["sources"]}
            )
    asset_by_url = {
        record["url"]: record["version"]
        for record in images.values()
        if record.get("url") and record.get("version", "") in image_assets
    }
    for record in images.values():
        if record.get("url"):
            put(
                m.image_records,
                {
                    "url": record["url"],
                    "asset_sha256": asset_by_url.get(record["url"]),
                    "version": record.get("version"),
                    "selected": record.get("selected"),
                    "selected_for": record.get("selectedFor"),
                    "appearance": record.get("appearance"),
                    "verified_text": record.get("verifiedText"),
                },
            )

    def image_link(*, block_id=None, method_id=None, url):
        put(
            m.image_links,
            {
                "id": fingerprint([block_id, method_id, url, asset_by_url.get(url)]),
                "block_id": block_id,
                "method_id": method_id,
                "url": url,
                "asset_sha256": asset_by_url.get(url),
            },
        )

    def store_block(sid, source_id, block):
        bid = fingerprint([sid, source_id])
        kind = (
            "table"
            if "table" in block or "rows" in block
            else "image"
            if "image" in block
            else "text"
        )
        put(
            m.original_blocks,
            {
                "id": bid,
                "snapshot_id": sid,
                "source_id": source_id,
                "kind": kind,
                "text": block.get("text", ""),
                "structure": block,
            },
        )
        for url in unique(urls_in(block)):
            image_link(block_id=bid, url=url)
        return bid

    for name, values in blocks.items():
        for source_id, block in values.items():
            store_block(snapshots[name], source_id, block)
    missing_meta = []

    def processing_run(snapshot_name, value, settings=None):
        settings = settings or {}
        model_record = value.get("model", {})
        if isinstance(model_record, str):
            model_record = {"model": model_record}
        provider = model_record.get("provider") or settings.get("provider")
        model = model_record.get("model") or settings.get(
            {
                "gemini": "geminiModel",
                "codex": "codexModel",
                "ollama": "ollamaModel",
            }.get(provider, "model")
        )
        if provider is None and model:
            provider = (
                "gemini"
                if model.startswith("gemini-")
                else "codex"
                if model.startswith("gpt-")
                else None
            )
        at = timestamp(value.get("at"))
        if not (provider and model and at and snapshot_name in snapshots):
            reason = "missing_model" if not model else "missing_processing_metadata"
            missing_meta.append(
                {
                    "snapshot": snapshot_name,
                    "provider": provider,
                    "model": model,
                    "at": value.get("at"),
                    "reason": reason,
                }
            )
            return None, reason
        sid = snapshots[snapshot_name]
        output = fingerprint(value.get("notes", value.get("facts", value)))
        input_version = (
            value.get("inputKey")
            or hashlib.sha256(snapshot_data[snapshot_name]["html"]).hexdigest()
        )
        if not isinstance(input_version, str) or not re.fullmatch(
            r"[0-9a-f]{64}", input_version
        ):
            raise ValueError("Invalid saved processing input version")
        rid = fingerprint([sid, provider, model, value["at"], input_version, output])
        put(
            m.processing_runs,
            {
                "id": rid,
                "snapshot_id": sid,
                "provider": provider,
                "model": model,
                "processed_at": at,
                "input_version": input_version,
                "output_fingerprint": output,
                "outcome": "failed"
                if value.get("message")
                else "complete"
                if value.get("complete")
                else "partial"
                if "notes" in value
                else "method_summary",
            },
        )
        return rid, None

    agent_runs = {}
    for entry in analysis.values():
        if entry.get("published"):
            published = entry["published"]
            agent_runs[entry["url"]] = processing_run(
                published["snapshot"], published, entry.get("settings")
            )
        for previous in entry.get("history", []):
            processing_run(
                previous.get("snapshot", entry.get("snapshot")),
                previous,
                entry.get("settings"),
            )
    recovered, needs, state_differences, claimable, node_claimable = (
        [],
        [],
        [],
        [],
        [],
    )
    for catalog_order, item in enumerate(items):
        aid, name = item["id"], item["discoverySnapshot"]
        sid = snapshots[name]
        nid = notice_for_url.get(item.get("officialUrl") or item.get("url"))
        if nid is None:
            raise ValueError("Activity has no owning official notice")
        available = {}
        for source in item["sources"]:
            original_id = source.get("original_id", source["id"])
            block = blocks[name].get(original_id)
            if block and (
                item["template"] == "agent-v1"
                or clean(source["text"]) == clean(block.get("text", ""))
            ):
                available[source["id"]] = fingerprint([sid, original_id])
                available[original_id] = fingerprint([sid, original_id])
        if item.get("original_note"):
            for source_id in [
                item["original_note"]["source"],
                *[method["source"] for method in item["original_note"]["methods"]],
            ]:
                if source_id in blocks[name]:
                    available[source_id] = fingerprint([sid, source_id])
        for key, record in images.items():
            note = record.get("verifiedText", {}).get(aid, {})
            if (
                note
                and note.get("version") == record.get("version")
                and (item["template"] != "agent-v1" or note.get("snapshot") == name)
            ):
                bid = store_block(
                    sid,
                    "verified-"
                    + aid
                    + "-"
                    + key
                    + "-"
                    + fingerprint([note["version"], note["text"]]),
                    {
                        "id": key,
                        "text": note["text"],
                        "images": [record["url"]],
                        "verified": True,
                    },
                )
                available[key] = bid
        requires = not bool(available)
        if item["template"] == "agent-v1":
            (needs if requires else recovered).append(aid)
        elif requires:
            needs.append(aid)
        image_versions = sorted(
            (url, asset_by_url.get(url))
            for url in unique(item.get("images", []) + item.get("sharedImages", []))
        )
        source_fp = fingerprint([sid, sorted(available.items()), image_versions])
        result_fp = fingerprint(
            [
                item["title"],
                [
                    {
                        "id": x["id"],
                        "title": x["title"],
                        "facts": x.get("original_method", {}).get(
                            "facts", summaries.get(x["id"], {}).get("facts")
                        ),
                    }
                    for x in item["methods"]
                ],
            ]
        )
        put(
            m.activities,
            {
                "id": aid,
                "notice_id": nid,
                "snapshot_id": sid,
                "title": item["title"],
                "catalog_order": catalog_order,
                "needs_reanalysis": requires,
                "source_fingerprint": source_fp,
                "result_fingerprint": result_fp,
            },
        )
        vid = fingerprint([aid, sid, source_fp, result_fp])
        context = note_context(
            item, agent_runs.get(item.get("officialUrl"), (None,))[0]
        )
        context["related_notices"] = [
            {"id": entry["id"], "title": entry["title"], "url": entry["url"]}
            for entry in entries.values()
            if entry["kind"] != "version"
            and any(
                activity["id"] == aid
                for block in entry.get("matches", [])
                for activity in block.get("activities", [])
            )
        ]
        put(
            m.activity_versions,
            {
                "id": vid,
                "activity_id": aid,
                "snapshot_id": sid,
                "source_fingerprint": source_fp,
                "result_fingerprint": result_fp,
                "note_context": context,
                "watch_context": watch_context(item, images),
                "image_context": {
                    "images": unique(item.get("images", [])),
                    "announcement": item["template"] == "agent-v1",
                    "snapshot": item.get("discoverySnapshot"),
                    "shop_images": item.get("shopImages", []),
                    "method_images": {
                        method["id"]: unique(
                            [
                                url
                                for url in method.get("images", [])
                                if url not in item.get("sharedImages", [])
                                or not method["sourceIds"]
                            ]
                        )
                        for method in item["methods"]
                        if method["kind"] == "method"
                    },
                },
                "payload": {
                    "title": item["title"],
                    "page_title": item["pageTitle"],
                    "template": item["template"],
                    "method_ids": [x["id"] for x in item["methods"]],
                    "source_ids": list(available),
                    "result_fingerprint": result_fp,
                },
            },
        )
        for source_id, bid in available.items():
            put(
                m.activity_blocks,
                {
                    "activity_id": aid,
                    "activity_version_id": vid,
                    "snapshot_id": sid,
                    "source_id": source_id,
                    "block_id": bid,
                },
            )

        append_periods(put, aid, sid, vid, available, timeline(item))
        for method in item["methods"]:
            if method["kind"] != "method":
                continue
            mid = method["id"]
            put(m.methods, {"id": mid, "activity_id": aid, "title": method["title"]})
            for source_id in unique(
                method["sourceIds"]
                + method.get("sharedSourceIds", [])
                + [
                    s.get("original_id")
                    for s in item["sources"]
                    if s["id"] in method["sourceIds"] and s.get("original_id")
                ]
            ):
                if source_id in available:
                    put(
                        m.method_blocks,
                        {
                            "method_id": mid,
                            "activity_version_id": vid,
                            "activity_id": aid,
                            "snapshot_id": sid,
                            "source_id": source_id,
                            "role": "own"
                            if source_id in method["sourceIds"]
                            else "shared",
                        },
                    )
            for url in unique(method.get("images", []) + item.get("sharedImages", [])):
                image_link(method_id=mid, url=url)
            is_agent = item["template"] == "agent-v1"
            if is_agent:
                run_id, run_reason = agent_runs.get(
                    item["officialUrl"], (None, "missing_processing_metadata")
                )
                candidates = method["original_method"]["facts"]
            elif mid in summaries:
                saved = summaries[mid]
                run_id, run_reason = processing_run(name, saved)
                candidates = [
                    {"kind": kind, **fact}
                    for kind, values in saved["facts"].items()
                    for fact in values
                ]
                # Remap legacy summary references by immutable source-content hash.
                if saved.get("references"):
                    current = {
                        fingerprint({k: v for k, v in s.items() if k != "id"}): s["id"]
                        for s in item["sources"]
                    }
                    candidates = [
                        {
                            **fact,
                            "source": current.get(
                                saved["references"].get(fact["source"])
                            ),
                        }
                        for fact in candidates
                    ]
            else:
                run_id, run_reason, candidates = None, None, []
            rejected_reward_indexes = set()
            for index, fact in enumerate(candidates):
                source_id = fact.get("source")
                reason = run_reason or (
                    "missing_original_block" if source_id not in available else None
                )
                if reason:
                    if fact["kind"] == "reward":
                        rejected_reward_indexes.add(index)
                    rejected.append(
                        {
                            "activity_id": aid,
                            "method_id": mid,
                            "index": index,
                            "kind": fact["kind"],
                            "source_id": source_id,
                            "reason": reason,
                            "fact_fingerprint": fingerprint(fact),
                        }
                    )
                    continue
                fact_id = fingerprint([run_id, vid, aid, mid, index, fact])
                context["fact_order"].append(fact_id)
                put(
                    m.facts,
                    {
                        "id": fact_id,
                        "run_id": run_id,
                        "activity_version_id": vid,
                        "activity_id": aid,
                        "method_id": mid,
                        "snapshot_id": sid,
                        "source_id": source_id,
                        "kind": fact["kind"],
                        "text": fact["text"],
                    },
                )
            period_data = timeline(item, method)
            append_periods(put, aid, sid, vid, available, period_data, mid)
            actual = activity_state(period_data, comparison_time)
            old = activity_state(
                timeline(item, method, strict_scope=False), comparison_time
            )
            if actual == "仍可領獎":
                claimable.append(mid)
            if old == "仍可領獎":
                node_claimable.append(mid)
            if actual != old:
                state_differences.append(
                    {
                        "activity_id": aid,
                        "method_id": mid,
                        "title": method["title"],
                        "node": old,
                        "python": actual,
                        "reason": (
                            "Child ranking claim does not extend the parent mini-game "
                            "section; Node scope error"
                        ),
                    }
                )
            for reward_index, reward in enumerate(
                activity_rewards(item, method, images)
            ):
                source_id = reward["source"]
                fact_index = (
                    method["sourceIds"].index(source_id)
                    if is_agent and source_id in method["sourceIds"]
                    else None
                )
                if source_id not in available:
                    if fact_index in rejected_reward_indexes:
                        continue
                    rejected.append(
                        {
                            "activity_id": aid,
                            "method_id": mid,
                            "index": fact_index
                            if fact_index is not None
                            else reward_index,
                            "kind": "reward",
                            "source_id": source_id,
                            "reason": "missing_original_block",
                            "fact_fingerprint": fingerprint(reward),
                        }
                    )
                    continue
                if is_agent and run_reason:
                    continue
                identity = {
                    k: reward[k]
                    for k in (
                        "name",
                        "source",
                        "quantity",
                        "group",
                        "category",
                        "condition",
                    )
                }
                rid = fingerprint([mid, vid, name, identity])
                put(
                    m.rewards,
                    {
                        "id": rid,
                        "activity_version_id": vid,
                        "method_id": mid,
                        "activity_id": aid,
                        "snapshot_id": sid,
                        "source_id": source_id,
                        "name": reward["name"],
                        "category": reward["category"],
                        "condition": reward["condition"],
                        "quantity": reward["quantity"],
                        "group_name": reward["group"],
                        "search_context": {
                            "order": reward_index,
                            "type": reward["type"],
                            "possible": reward["possible"],
                        },
                    },
                )
                append_periods(
                    put,
                    aid,
                    sid,
                    vid,
                    available,
                    {"claim": period_data["claim"]},
                    mid,
                    rid,
                )
    return rows, {
        "agent_original_blocks_recovered": recovered,
        "needs_reanalysis": needs,
        "rejected_facts": rejected,
        "processing_metadata_rejections": missing_meta,
        "status_comparison": {
            "fixed_now": comparison_time.isoformat(),
            "claimable_method_ids": claimable,
            "node_claimable_method_ids": node_claimable,
            "differences": state_differences,
        },
    }
