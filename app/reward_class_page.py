"""Read-only current-name inventory and the private classification table view."""

import math
from urllib.parse import urlencode

import sqlalchemy as sa

from app import models as m
from app.cash_slot_store import MANUAL_SLOTS
from app.cash_slot_store import available as slots_available
from app.reward_class_store import available as classes_available
from app.reward_classes import CLASSES, FINE_CLASSES
from app.search_terms import normalize_name, normalize_search
from app.term_store import load_terms

SOURCES = {
    "manual": "你修正",
    "term": "類別詞",
    "model": "模型",
    "uncertain": "待確認",
    "legacy": "舊規則（未分類）",
    "not-item": "不是道具",
}


def available(connection):
    if not classes_available(connection):
        return False
    schema = (
        connection.get_execution_options().get("schema_translate_map", {}).get(None)
    )
    return sa.inspect(connection).has_table("reward_class_jobs", schema=schema)


def inventory(connection):
    versions, activities, rewards = m.activity_versions, m.activities, m.rewards
    query = (
        sa.select(rewards, activities.c.title.label("activity_title"))
        .join(versions, rewards.c.activity_version_id == versions.c.id)
        .join(
            activities,
            sa.and_(
                activities.c.id == rewards.c.activity_id,
                activities.c.snapshot_id == versions.c.snapshot_id,
                activities.c.source_fingerprint == versions.c.source_fingerprint,
                activities.c.result_fingerprint == versions.c.result_fingerprint,
            ),
        )
    )
    terms = load_terms(connection)
    grouped = {}
    for row in connection.execute(query.order_by(rewards.c.name)).mappings():
        key = normalize_name(row["name"])
        if not key:
            continue
        entry = grouped.setdefault(
            key,
            dict(
                key=key,
                name=row["name"],
                variants=set(),
                methods=set(),
                old_categories=set(),
                headers=set(),
                sources=set(),
                origins={},
            ),
        )
        entry["variants"].add(row["name"])
        entry["methods"].add(row["method_id"])
        entry["sources"].add((row["snapshot_id"], row["source_id"]))
        origin = entry["origins"].setdefault(
            row["activity_id"],
            dict(
                id=row["activity_id"],
                title=row["activity_title"],
                headers=set(),
                sources=set(),
            ),
        )
        origin["sources"].add((row["snapshot_id"], row["source_id"]))
        if row["group_name"]:
            origin["headers"].add(row["group_name"])
        if row["category"]:
            entry["old_categories"].add(row["category"])
        if row["group_name"]:
            entry["headers"].add(row["group_name"])
    for row in grouped.values():
        resolved = terms.classify(
            row["name"], next(iter(sorted(row["old_categories"])), None)
        )
        row.update(resolved)
        row["cash_slot"] = terms.cash_slot(row["name"])
        row["unclassified"] = (
            row["key"] not in (terms.classes or {}) and resolved["source"] == "舊規則"
        )
        row["source_key"] = (
            "not-item"
            if resolved["not_item"]
            else "uncertain"
            if resolved["uncertain"]
            else {
                "逐名稱修正": "manual",
                "類別詞": "term",
                "模型": "model",
                "舊規則": "legacy",
            }[resolved["source"]]
        )
        row["badge"] = SOURCES[row["source_key"]]
        row["method_count"] = len(row["methods"])
    return grouped


def pending_inputs(connection, rows):
    pending = [row for row in rows.values() if row["unclassified"]]
    sources = set().union(*(row["sources"] for row in pending)) if pending else set()
    from app.reward_tables import extract_table

    headers = {}
    if sources:
        for block in connection.execute(
            sa.select(m.original_blocks).where(
                sa.tuple_(
                    m.original_blocks.c.snapshot_id, m.original_blocks.c.source_id
                ).in_(sources),
                m.original_blocks.c.kind == "table",
            )
        ).mappings():
            headers[(block["snapshot_id"], block["source_id"])] = extract_table(
                block["structure"], safety=False
            )["headings"]
    return [
        dict(
            id=row["key"],
            name=row["name"],
            old_categories=sorted(row["old_categories"]),
            headers=sorted(
                row["headers"]
                | {
                    value
                    for source in row["sources"]
                    for value in headers.get(source, [])
                }
            ),
        )
        for row in pending
    ]


def filters(params):
    result = {
        key: params.get(key, "")
        for key in ("q", "big", "source", "uncertain", "unclassified", "slot")
    }
    if (
        len(result["q"]) > 500
        or result["big"] not in {"", *CLASSES}
        or result["source"] not in {"", *SOURCES}
        or result["slot"] not in {"", "未知", *MANUAL_SLOTS}
    ):
        raise ValueError("請選擇有效的篩選條件，搜尋不得超過 500 字。")
    if any(result[key] not in {"", "1"} for key in ("uncertain", "unclassified")):
        raise ValueError("請選擇有效的篩選條件。")
    try:
        page = int(params.get("page", "1"))
    except (ValueError, TypeError):
        raise ValueError("頁碼必須是正整數。") from None
    if page < 1:
        raise ValueError("頁碼必須是正整數。")
    return result, page


def query_string(params):
    values, page = filters(params)
    return urlencode(
        {
            **{key: value for key, value in values.items() if value},
            **({"page": page} if page != 1 else {}),
        }
    )


def view(connection, params):
    values, page = filters(params)
    ready = available(connection)
    result = dict(
        ready=ready,
        filters=values,
        big_classes=CLASSES,
        fine_classes=FINE_CLASSES,
        sources=SOURCES,
        rows=[],
        total=0,
        pages=1,
        page=1,
        unclassified_count=0,
        uncertain_count=0,
        not_item_count=0,
        active_job=None,
        slots_ready=slots_available(connection),
        slots=MANUAL_SLOTS,
    )
    if not ready:
        return result
    entries = inventory(connection)
    result.update(
        unclassified_count=sum(r["unclassified"] for r in entries.values()),
        uncertain_count=sum(r["uncertain"] for r in entries.values()),
        not_item_count=sum(r["not_item"] for r in entries.values()),
    )
    selected = [
        r
        for r in entries.values()
        if (
            not values["q"]
            or any(
                normalize_search(values["q"]) in normalize_search(v)
                for v in r["variants"]
            )
        )
        and (not values["big"] or r["big"] == values["big"])
        and (not values["source"] or r["source_key"] == values["source"])
        and (not values["uncertain"] or r["uncertain"])
        and (not values["unclassified"] or r["unclassified"])
        and (
            not values["slot"]
            or r["fine"] == "點裝"
            and not r["not_item"]
            and (r["cash_slot"]["slot"] or "未知") == values["slot"]
        )
    ]
    selected.sort(key=lambda r: (not r["uncertain"], not r["not_item"], r["key"]))
    pages = max(1, math.ceil(len(selected) / 50))
    page = min(page, pages)
    visible = selected[(page - 1) * 50 : page * 50]
    from app.reward_tables import extract_table

    sources = {source for row in visible for source in row["sources"] if source[1]}
    headings = {}
    if sources:
        for block in connection.execute(
            sa.select(m.original_blocks).where(
                sa.tuple_(
                    m.original_blocks.c.snapshot_id, m.original_blocks.c.source_id
                ).in_(sources),
                m.original_blocks.c.kind == "table",
            )
        ).mappings():
            headings[(block["snapshot_id"], block["source_id"])] = extract_table(
                block["structure"], safety=False
            )["headings"]
    histories = {}
    if visible:
        table = m.reward_class_corrections
        for row in connection.execute(
            sa.select(table)
            .where(table.c.normalized_name.in_([r["key"] for r in visible]))
            .order_by(table.c.version.desc())
        ).mappings():
            histories.setdefault(row["normalized_name"], []).append(dict(row))
    slot_histories = {}
    if visible and result["slots_ready"]:
        table = m.cash_slot_corrections
        for old in connection.execute(
            sa.select(table)
            .where(table.c.normalized_name.in_([r["key"] for r in visible]))
            .order_by(table.c.version.desc())
        ).mappings():
            slot_histories.setdefault(old["normalized_name"], []).append(dict(old))
    for row in visible:
        row["slot_history"] = slot_histories.get(row["key"], [])
        origins = sorted(row["origins"].values(), key=lambda r: (r["title"], r["id"]))
        row["origin_extra"] = max(0, len(origins) - 3)
        row["origin_examples"] = [
            dict(
                id=r["id"],
                title=r["title"],
                headers=sorted(
                    r["headers"]
                    | {h for source in r["sources"] for h in headings.get(source, [])}
                ),
            )
            for r in origins[:3]
        ]
        row["history"] = histories.get(row["key"], [])
        row["has_correction"] = bool(
            row["history"] and not row["history"][0]["cleared"]
        )
    result.update(
        rows=visible,
        total=len(selected),
        pages=pages,
        page=page,
        back_query=query_string({**values, "page": str(page)}),
        previous="/rewards/classes?" + query_string({**values, "page": str(page - 1)})
        if page > 1
        else None,
        next="/rewards/classes?" + query_string({**values, "page": str(page + 1)})
        if page < pages
        else None,
        estimated_calls=math.ceil(result["unclassified_count"] / 25),
    )
    result["active_job"] = (
        connection.execute(
            sa.select(m.reward_class_jobs).where(
                m.reward_class_jobs.c.status.in_(["queued", "running"])
            )
        )
        .mappings()
        .first()
    )
    return result
