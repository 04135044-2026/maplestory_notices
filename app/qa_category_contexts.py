"""Opt-in category evidence: complete reward lists before optional raw blocks."""

import json

import sqlalchemy as sa

from app import models as m
from app import site_retrieval
from app.qa_answer_cards import official_table_rows

PROMPT_SUFFIX = """
「獎勵清單」（reward_list）與「表格列」（table_rows）是依規則從官方表格整理的資料，
可以當作依據；兩者都依來源區塊合併，引用時使用所屬的 block_id。
reward_list 的 items 每一列依序為名稱、數量、條件；尾端空值省略，
中間的 null 表示該欄未提供。table_rows 的 header 是表頭，rows 是各列原文。
清單沒有寫的條件、期間，只能從原文區塊回答；原文沒有提供時標為資料不足。
"""

PARTIAL_ANSWER_SUFFIX = """
reward_list 與 table_rows 已由網站依 category_scope 篩選，可以直接視為問題所問的類別，
不需要原文另外寫出類別名稱；未拆解的表格列仍須依原文確認項目。
category_scope 指出問題用詞比細類窄時，只列名稱或原文能確認屬於該用詞的項目。
問題附帶的條件（例如是否免費、某段期間）原文沒有寫明時，仍列出能確認的項目，
在說明中寫出哪個條件無法確認，並標為資料不足；只有完全沒有符合類別的項目時才拒答。
"""


def category_scope(terms, question, *, unknown_slots=0):
    from app.reward_classes import CLASSES, FINE_CLASSES
    from app.search_terms import (
        CATEGORY_SYNONYMS,
        FULL_FINE_SYNONYMS,
        QUESTION_CATEGORY_SYNONYMS,
        SCOPE_LABELS,
        normalize_name,
    )

    targets = terms.category_targets(question)
    if terms.category_labels(question) == ["外觀"]:
        targets = {"外觀與收藏"}
    descriptions = []
    slots = terms.slot_targets(question)
    for big, fine_classes in CLASSES.items():
        if big in targets:
            descriptions.append(f"{big}（大類：{'、'.join(fine_classes)}）")
        else:
            descriptions.extend(
                (
                    f"點裝・{'、'.join(sorted(slots))}（細類）"
                    if fine == "點裝" and slots
                    else f"{fine}（細類）"
                )
                for fine in fine_classes
                if fine in targets
            )
    descriptions.extend(sorted(targets - {*CLASSES, *FINE_CLASSES}))
    needle = normalize_name(question)
    if terms.classes is not None:
        for original, display in SCOPE_LABELS.items():
            needle = needle.replace(normalize_name(original), normalize_name(display))
    labels = terms.category_labels(question)
    full_fines = {
        fine
        for label in labels
        if terms.classes is not None and label in FULL_FINE_SYNONYMS
        for fine in terms.label_targets(label, question)
    }
    for label in labels:
        if terms.classes is not None and label in FULL_FINE_SYNONYMS:
            continue
        if label not in CATEGORY_SYNONYMS and label not in QUESTION_CATEGORY_SYNONYMS:
            continue
        for fine in terms.label_targets(label, question):
            if fine == "點裝" and slots:
                continue
            if fine not in FINE_CLASSES:
                continue
            display = SCOPE_LABELS.get(label, label)
            if (
                fine in full_fines
                or normalize_name(fine) in needle
                or any(
                    part != display and normalize_name(part) in needle
                    for part in fine.split("與")
                )
            ):
                continue
            descriptions.append(
                f"{display}（清單為整個{fine}細類，需再依名稱或原文確認是{display}）"
            )
    if slots:
        if "外觀與收藏" in targets:
            descriptions.append("點裝・" + "、".join(sorted(slots)))
        if "套組" in slots:
            from app.cash_slots import SET_NOTE

            descriptions.append(SET_NOTE)
        descriptions.append(f"另有 {unknown_slots} 項點裝部位未知")
    return "已依問題類別篩選：" + "；".join(descriptions)


def human_json(contexts, question, now, *, category_scope=None):
    from app.image_evidence import public_contexts

    return json.dumps(
        {
            "now": now.isoformat(),
            "question": question,
            "contexts": public_contexts(contexts),
            **(
                {"category_scope": category_scope} if category_scope is not None else {}
            ),
        },
        ensure_ascii=False,
    )


def grouped_rewards(items):
    groups = {}
    for item in items:
        values = [item[k] for k in ("name", "quantity", "condition")]
        while values[-1] is None:
            values.pop()
        groups.setdefault(item["block_id"], []).append(values)
    return [{"block_id": bid, "items": values} for bid, values in groups.items()]


def grouped_tables(rows):
    groups = {}
    for row in rows:
        group = groups.setdefault(
            row["block_id"],
            {"block_id": row["block_id"], "header": row["header"], "rows": []},
        )
        group["rows"].append(row["text"])
    return list(groups.values())


def category_material(connection, question, contexts, terms):
    """Read current rewards and linked tables without changing retrieval or data."""
    keys = {(c["activity_id"], c["method_id"]) for c in contexts}
    rewards = {}
    if keys:
        query = (
            sa.select(m.rewards, m.activity_blocks.c.block_id.label("reward_block_id"))
            .join(m.activities, m.rewards.c.activity_id == m.activities.c.id)
            .join(
                m.activity_versions,
                sa.and_(
                    m.rewards.c.activity_version_id == m.activity_versions.c.id,
                    m.activities.c.snapshot_id == m.activity_versions.c.snapshot_id,
                    m.activities.c.source_fingerprint
                    == m.activity_versions.c.source_fingerprint,
                    m.activities.c.result_fingerprint
                    == m.activity_versions.c.result_fingerprint,
                ),
            )
            .outerjoin(
                m.activity_blocks,
                sa.and_(
                    m.rewards.c.activity_id == m.activity_blocks.c.activity_id,
                    m.rewards.c.activity_version_id
                    == m.activity_blocks.c.activity_version_id,
                    m.rewards.c.snapshot_id == m.activity_blocks.c.snapshot_id,
                    m.rewards.c.source_id == m.activity_blocks.c.source_id,
                ),
            )
            .where(sa.tuple_(m.rewards.c.activity_id, m.rewards.c.method_id).in_(keys))
            .order_by(m.rewards.c.id)
        )
        for row in connection.execute(query).mappings():
            rewards.setdefault((row["activity_id"], row["method_id"]), []).append(row)
    table_ids = set(
        connection.scalars(
            sa.select(m.original_blocks.c.id).where(m.original_blocks.c.kind == "table")
        )
    )
    material, unmapped = [], 0
    for context in contexts:
        aid, mid = context["activity_id"], context["method_id"]
        current = rewards.get((aid, mid), [])
        sources = {r["source_id"] for r in current}
        items, rows, references = [], [], []
        for reward in current:
            if terms.classify(reward["name"], reward["category"])["not_item"]:
                continue
            if not terms.matches_category(reward["name"], question):
                continue
            block_id = reward["reward_block_id"]
            if block_id is None:
                unmapped += 1
                continue
            item = {
                "name": reward["name"],
                "quantity": reward["quantity"],
                "condition": reward["condition"],
                "group": reward["group_name"],
                "block_id": block_id,
            }
            if (
                terms.slot_targets(question)
                and terms.classify(reward["name"], reward["category"])["fine"] == "點裝"
                and terms.cash_slot(reward["name"])["slot"] == "套組"
            ):
                from app.cash_slots import SET_NOTE

                item["condition"] = "；".join(
                    filter(None, (item["condition"], SET_NOTE))
                )
            items.append(item)
            references.append({"id": block_id, "source_id": reward["source_id"]})
            rows.append(
                {
                    "kind": "reward",
                    "activity_id": aid,
                    "method_id": mid,
                    "reward_id": reward["id"],
                    **{k: v for k, v in item.items() if k != "group"},
                }
            )
        fallback = {
            **context,
            "blocks": [
                b
                for b in context["blocks"]
                if b["id"] in table_ids and b["source_id"] not in sources
            ],
        }
        original = official_table_rows(connection, question, [fallback], terms)
        rows.extend({"kind": "original", **row} for row in original)
        material.append(
            {
                "context": {
                    **context,
                    "blocks": [],
                    "reward_list": grouped_rewards(items),
                    "table_rows": grouped_tables(original),
                },
                "rows": rows,
                "references": references,
            }
        )
    return material, unmapped


def assemble_contexts(
    contexts, material, question, now, *, unmapped_reward_count=0, category_scope=None
):
    """Two passes over an unchanged method order, counting the exact human JSON."""

    def fits(values):
        return (
            len(human_json(values, question, now, category_scope=category_scope))
            <= site_retrieval.MAX_CONTEXT_JSON_CHARS
        )

    if not fits([]):
        raise ValueError("Question exceeds the context JSON limit")
    selected, rows, seen_rows = [], [], set()
    methods_truncated = context_truncated = False
    for entry in material:
        candidate = {**entry["context"], "blocks": []}
        if not fits([*selected, candidate]):
            methods_truncated = True
            break
        selected.append(candidate)
        for row in entry["rows"]:
            key = (
                (row["activity_id"], "reward", row["reward_id"])
                if row["kind"] == "reward"
                else (row["activity_id"], row["block_id"], row["row_index"])
            )
            if key not in seen_rows:
                seen_rows.add(key)
                rows.append(row)
    seen_blocks = set()
    for source, target in zip(contexts, selected, strict=False):
        for block in source["blocks"]:
            if "image_reference" in block:
                continue
            if block["id"] in seen_blocks:
                continue
            target["blocks"].append(block)
            if not fits(selected):
                target["blocks"].pop()
                context_truncated = True
                break
            seen_blocks.add(block["id"])
        if context_truncated:
            break
    from app.image_evidence import append_images

    context_truncated |= append_images(selected, contexts, question, fits)
    seen_blocks.update(b["id"] for c in selected for b in c["blocks"])
    allowed = {}
    for source, target, entry in zip(contexts, selected, material, strict=False):
        listed = {i["block_id"] for i in target["reward_list"] + target["table_rows"]}
        mapped = {b["id"]: b for b in source["blocks"] + entry.get("references", [])}
        for block in mapped.values():
            if block["id"] in listed or block["id"] in seen_blocks:
                allowed.setdefault(block["id"], []).append(
                    {
                        "activity_id": source["activity_id"],
                        "method_id": source["method_id"],
                        "source_id": block["source_id"],
                        "block_id": block["id"],
                        **(
                            {"time_reference": block["time_reference"]}
                            if "time_reference" in block
                            else {}
                        ),
                    }
                )
    return {
        "contexts": selected,
        "allowed": allowed,
        "table_rows": rows,
        "trace": {
            "methods_truncated": methods_truncated,
            "context_truncated": context_truncated,
            "unmapped_reward_count": unmapped_reward_count,
            "reward_list_count": sum(
                len(group["items"]) for c in selected for group in c["reward_list"]
            ),
        },
    }


def category_contexts(
    connection, question, contexts, terms, now, *, qa_v3=False, include_all=None
):
    material, unmapped = category_material(connection, question, contexts, terms)
    unknown = set()
    if terms.slot_targets(question):
        from app.search_terms import normalize_name

        keys = {(c["activity_id"], c["method_id"]) for c in contexts}
        if include_all is not None:
            from app.site_retrieval import ACTIVE_STATES, catalog

            _, methods = catalog(connection, now, terms)
            keys = {
                (row["activity_id"], mid)
                for mid, row in methods.items()
                if include_all or row["state"] in ACTIVE_STATES
            }
        query = (
            sa.select(m.rewards)
            .join(m.activities, m.rewards.c.activity_id == m.activities.c.id)
            .join(
                m.activity_versions,
                sa.and_(
                    m.rewards.c.activity_version_id == m.activity_versions.c.id,
                    m.activities.c.snapshot_id == m.activity_versions.c.snapshot_id,
                    m.activities.c.source_fingerprint
                    == m.activity_versions.c.source_fingerprint,
                    m.activities.c.result_fingerprint
                    == m.activity_versions.c.result_fingerprint,
                ),
            )
            .where(sa.tuple_(m.rewards.c.activity_id, m.rewards.c.method_id).in_(keys))
        )
        for row in connection.execute(query).mappings():
            resolved = terms.classify(row["name"], row["category"])
            if (
                resolved["fine"] == "點裝"
                and not resolved["not_item"]
                and terms.cash_slot(row["name"])["slot"] is None
            ):
                unknown.add(normalize_name(row["name"]))
    scope = (
        category_scope(terms, question, unknown_slots=len(unknown)) if qa_v3 else None
    )
    result = assemble_contexts(
        contexts,
        material,
        question,
        now,
        unmapped_reward_count=unmapped,
        category_scope=scope,
    )
    if scope is not None:
        result["category_scope"] = scope
    return result
