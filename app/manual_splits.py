"""Append-only personal split versions and their replaceable source projection."""

from collections import Counter
from copy import deepcopy

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from app import models as m
from app.node_backup.html import OFFICIAL, merge_manual, reconcile
from app.notice_rules import effective_rule
from app.row_builder import build_rows
from app.row_writer import write_rows
from app.rule_splitting import split_notice
from app.split_projection import (
    affected_activities,
    current_rows,
    preserve_method_data,
    retired_item,
)
from app.split_rules import SplitError, editor_methods, manual_activity, review_document


def automatic_items(notice, html, *, has_agents=False):
    return split_notice(
        notice, html, notice.get("rule_version", "node"), has_agents=has_agents
    )


def combine(notice, html, entries, *, has_agents=False):
    items = automatic_items(notice, html, has_agents=has_agents)
    if (
        has_agents
        or notice["url"] == OFFICIAL
        or notice.get("rule_version") in {"v1", "v2"}
    ):
        result = merge_manual(items, deepcopy(entries))
        if notice.get("rule_version") == "v2":
            from app.period_reference import reference_date

            reference = reference_date(html, notice.get("published_date"))
            # The model tree stays excluded from manual projection. Recover
            # only the official global date context used by the v2 rule tree;
            # checkbox source roles must not change the period parser's input.
            rule_items = items or automatic_items(notice, html)
            version_period = next(
                (
                    source
                    for item in rule_items
                    for source in item["sources"]
                    if source.get("scope", "").startswith("版本共用期間")
                ),
                None,
            )
            for item in result:
                item.update(
                    period_rule="v2",
                    period_reference=reference,
                    period_version=version_period,
                )
        return result
    result = reconcile(items, deepcopy(entries))
    # Preserve inferred periods; manual assignments override every other owner.
    for entry in entries:
        for item in result:
            if item["id"] != entry["id"]:
                item["methods"] = [
                    m for m in item["methods"] if m["id"] != entry["methods"][0]["id"]
                ]
    return result


def split_view(connection, nid, *, method="", version="", form=None):
    """Read split editing data in a bounded number of SELECTs."""
    fallback = (
        select(m.source_snapshots.c.id)
        .where(m.source_snapshots.c.notice_id == nid)
        .order_by(
            m.source_snapshots.c.captured_at.desc().nullslast(), m.source_snapshots.c.id
        )
        .limit(1)
        .correlate(None)
        .scalar_subquery()
    )
    notice = (
        connection.execute(
            select(
                m.notices,
                m.source_snapshots.c.id.label("current_snapshot"),
                m.source_snapshots.c.html,
                m.source_snapshots.c.captured_at.label("current_at"),
                effective_rule().label("rule_version"),
                m.notice_registry.c.published_date,
            )
            .outerjoin(
                m.notice_registry, m.notice_registry.c.notice_id == m.notices.c.id
            )
            .outerjoin(
                m.notice_rule_versions,
                m.notice_rule_versions.c.notice_id == m.notices.c.id,
            )
            .join(
                m.source_snapshots,
                m.source_snapshots.c.id
                == func.coalesce(m.notice_registry.c.snapshot_id, fallback),
            )
            .where(m.notices.c.id == nid)
        )
        .mappings()
        .first()
    )
    if notice is None:
        raise SplitError("找不到已保存的公告原文。", 404)
    notice = dict(notice)
    history = [
        dict(r)
        for r in connection.execute(
            select(m.split_versions)
            .where(m.split_versions.c.notice_id == nid)
            .order_by(m.split_versions.c.id.desc())
        ).mappings()
    ]
    imported = (
        connection.execute(
            select(m.imported_split_reviews).where(
                m.imported_split_reviews.c.notice_id == nid
            )
        )
        .mappings()
        .first()
    )
    selected = history[0] if history else imported
    viewing_old = bool(version)
    if version:
        selected = next((r for r in history if str(r["id"]) == version), None)
        if selected is None:
            raise SplitError("找不到拆分版本。", 404)
    snapshot_id = selected["snapshot_id"] if selected else notice["current_snapshot"]
    snapshot = dict(
        connection.execute(
            select(m.source_snapshots).where(m.source_snapshots.c.id == snapshot_id)
        )
        .mappings()
        .one()
    )
    existing = [
        dict(r)
        for r in connection.execute(
            select(
                m.activities,
                m.activity_versions.c.payload,
                m.activity_versions.c.id.label("version_id"),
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
            .order_by(m.activities.c.catalog_order, m.activities.c.id)
        ).mappings()
    ]
    if notice.get("rule_version") == "v2":
        from app.summary_sources import load_contexts

        fact_counts = {
            (c["activity_id"], c["method_id"]): c["summary_fact_count"]
            for c in load_contexts(connection, [nid])
        }
    else:
        fact_counts = {
            (r.activity_id, r.method_id): r.total
            for r in connection.execute(
                select(
                    m.facts.c.activity_id,
                    m.facts.c.method_id,
                    func.count().label("total"),
                )
                .where(
                    m.facts.c.activity_version_id.in_(
                        [a["version_id"] for a in existing]
                    )
                )
                .group_by(m.facts.c.activity_id, m.facts.c.method_id)
            )
        }
    html = bytes(snapshot["html"]).decode("utf-8")
    entries = deepcopy(selected["entries"]) if selected else []
    has_agents = any(a["id"].startswith("agent-") for a in existing)
    items = combine(notice, html, entries, has_agents=has_agents)
    current_document = review_document(bytes(notice["html"]).decode("utf-8"))
    document = review_document(html) if viewing_old else current_document
    stale = snapshot_id != notice["current_snapshot"]
    editors = editor_methods(notice, html, items, stale=stale and not viewing_old)
    originals = {child["id"]: child for a in items for child in a["methods"]}
    for editor in editors:
        original = originals[editor["id"]]
        count = fact_counts.get((editor["parent"], editor["id"]), 0)
        editor["summary_warning"] = ""
        if count and not stale and not viewing_old:
            changed = set(editor["own"]) != set(original["sourceIds"]) or set(
                editor["shared"]
            ) != set(original.get("sharedSourceIds", []))
            condition = "儲存後" if changed else "改變名稱或勾選的區塊後儲存，"
            editor["summary_warning"] = (
                f"這個方法目前有 {count} 條摘要。{condition}摘要會移除，"
                "需要重新產生並套用摘要後才會恢復。"
            )
        editor["shared_only_warning"] = (
            "這個方法原本只有共用條件，儲存前至少要勾選一個方法內容。"
            if not original["sourceIds"] and not viewing_old
            else ""
        )
    initial = {
        "target": [""],
        "parent": [""],
        "title": [""],
        "method": [""],
        "own": [],
        "shared": [],
    }
    editing = next(
        (child for child in editors if child["id"] == method),
        None,
    )
    if method and editing is None:
        raise SplitError("選取的方法已不在這份公告。", 404)
    if editing:
        child = editing
        initial.update(
            target=[child["id"]],
            parent=[child["parent"]],
            method=[child["title"]],
            own=child["own"],
            shared=child["shared"],
        )
    if form is not None:
        initial.update(form)
    rules = {
        child["id"]
        for a in automatic_items(notice, html, has_agents=has_agents)
        for child in a["methods"]
    }
    used = {}
    names = Counter(child["title"] for child in editors)
    activity_names = {a["id"]: a["title"] for a in items}
    for child in editors:
        name = child["title"]
        if names[name] > 1:
            name += f"（{activity_names[child['parent']]}）"
        for role in ("own", "shared"):
            for bid in child[role]:
                used.setdefault(bid, {"own": [], "shared": []})[role].append(name)
    edit_anchors = {
        child["id"]: next(
            (
                block["id"]
                for block in document["blocks"]
                if block["id"] in (child["own"] or child["shared"])
            ),
            "",
        )
        for child in editors
    }
    selected_editor = next(
        (child for child in editors if child["id"] == initial["target"][0]), {}
    )
    return {
        "notice": notice,
        "history": history,
        "snapshot": snapshot,
        "entries": entries,
        "items": items,
        "document": document,
        "current_fingerprint": current_document["fingerprint"],
        "stale": stale,
        "viewing_old": viewing_old,
        "form": initial,
        "editor_data": editors,
        "summary_warning": selected_editor.get("summary_warning", ""),
        "shared_only_warning": selected_editor.get("shared_only_warning", ""),
        "unmapped": next(
            (
                child["unmapped"]
                for child in editors
                if child["id"] == initial["target"][0]
            ),
            [],
        ),
        "rule_methods": rules,
        "used": used,
        "edit_anchors": edit_anchors,
        "existing": existing,
        "agents": [a for a in existing if a["id"].startswith("agent-")],
    }


def project_split(
    connection,
    notice,
    snapshot,
    entries,
    now,
    *,
    previous_entries=None,
    table_rewards=True,
):
    html = bytes(snapshot["html"]).decode("utf-8")
    old = current_rows(connection, notice["id"])
    has_agents = any(a["id"].startswith("agent-") for a in old)
    items = combine(notice, html, entries, has_agents=has_agents)
    if previous_entries is None:
        previous_entries = (
            connection.scalar(
                select(m.imported_split_reviews.c.entries).where(
                    m.imported_split_reviews.c.notice_id == notice["id"]
                )
            )
            or []
        )
    affected = affected_activities(previous_entries, entries, old, items)
    items = [a for a in items if a["id"] in affected]
    active = {a["id"] for a in items}
    retired = set()
    for prior in old:
        if prior["id"] in affected and prior["id"] not in active:
            retired.add(prior["id"])
            items.append(retired_item(prior, notice))
    untouched_facts = connection.scalar(
        select(func.count())
        .select_from(m.facts)
        .where(
            m.facts.c.activity_version_id.in_(
                [a["version_id"] for a in old if a["id"] not in affected]
            )
        )
    )
    if not items:
        return {"affected": [], "new_versions": 0, "preserved_facts": untouched_facts}
    for item in items:
        item["discoverySnapshot"] = snapshot["filename"]
    rows, _ = build_rows(
        notices={notice["id"]: notice},
        snapshot_data={
            snapshot["filename"]: {
                "notice_id": notice["id"],
                "html": bytes(snapshot["html"]),
                "captured_at": snapshot["captured_at"],
            }
        },
        items=items,
        comparison_time=now,
    )
    orders = {a["id"]: a["catalog_order"] for a in old}
    next_order = (
        connection.scalar(select(func.max(m.activities.c.catalog_order))) or 0
    ) + 1
    for row in rows["activities"].values():
        row["catalog_order"] = orders.get(row["id"], next_order)
        next_order += row["id"] not in orders
    for row in rows["activity_versions"].values():
        if row["activity_id"] in retired or not row["payload"]["method_ids"]:
            row["watch_context"] = []
    copied = preserve_method_data(connection, rows, old, table_rewards=table_rewards)
    current_versions = {a["version_id"] for a in old}
    report = {
        "affected": sorted(affected),
        "new_versions": sum(
            r["id"] not in current_versions for r in rows["activity_versions"].values()
        ),
        "preserved_facts": untouched_facts + copied,
        "copied_facts": copied,
        "untouched_facts": untouched_facts,
    }
    write_rows(connection, rows, table_rewards=table_rewards)
    return report


def apply_split(connection, nid, form, now):
    connection.execute(select(func.pg_advisory_xact_lock(160012)))
    view = split_view(connection, nid)
    if form.get("fingerprint", [""])[0] != view["current_fingerprint"]:
        raise SplitError("來源已更新，請重新核對人工歸屬。", 409)
    action = form.get("action", ["save"])[0]
    current = view["notice"]
    snapshot = (
        connection.execute(
            select(m.source_snapshots).where(
                m.source_snapshots.c.id == current["current_snapshot"]
            )
        )
        .mappings()
        .one()
    )
    entries = deepcopy(view["entries"]) if not view["stale"] else []
    if action == "restore":
        previous = next(
            (
                r
                for r in view["history"]
                if str(r["id"]) == form.get("version", [""])[0]
            ),
            None,
        )
        if previous is None:
            raise SplitError("找不到可還原的版本。", 404)
        snapshot = (
            connection.execute(
                select(m.source_snapshots).where(
                    m.source_snapshots.c.id == previous["snapshot_id"]
                )
            )
            .mappings()
            .one()
        )
        entries = deepcopy(previous["entries"])
        operation = "restore"
    elif action == "remove":
        target = form.get("target", [""])[0]
        if target in view["rule_methods"] or not any(
            e["methods"][0]["id"] == target for e in view["entries"]
        ):
            raise SplitError("只能移除人工新增的方法。")
        if view["stale"]:
            raise SplitError("來源已更新，請先依新原文核對拆分。", 409)
        entries = [e for e in entries if e["methods"][0]["id"] != target]
        operation = "remove"
    elif action == "save":
        document = review_document(bytes(snapshot["html"]).decode("utf-8"))
        available = {
            a["id"]: a
            for a in automatic_items(
                current,
                bytes(snapshot["html"]).decode("utf-8"),
                has_agents=bool(view["agents"]),
            )
        }
        available.update({a["id"]: a for a in view["items"]})
        entry = manual_activity(document, form, list(available.values()), current)
        target = entry["methods"][0]["id"]
        editing = bool(form.get("target", [""])[0])
        entries = [e for e in entries if e["methods"][0]["id"] != target] + [entry]
        operation = "adjust" if editing else "add"
    else:
        raise SplitError("不支援的拆分動作。")
    document = review_document(bytes(snapshot["html"]).decode("utf-8"))
    connection.execute(
        m.split_versions.insert().values(
            notice_id=nid,
            snapshot_id=snapshot["id"],
            fingerprint=document["fingerprint"],
            entries=entries,
            action=operation,
            created_at=now,
        )
    )
    project_split(
        connection, current, snapshot, entries, now, previous_entries=view["entries"]
    )


def reapply_splits(connection, now, nid=None, *, table_rewards=True):
    latest = (
        select(
            m.split_versions.c.notice_id, func.max(m.split_versions.c.id).label("id")
        )
        .group_by(m.split_versions.c.notice_id)
        .subquery()
    )
    query = (
        select(
            m.split_versions,
            m.notices.c.url,
            m.notices.c.title,
            m.notices.c.kind,
            effective_rule().label("rule_version"),
        )
        .join(latest, latest.c.id == m.split_versions.c.id)
        .join(m.notices, m.notices.c.id == m.split_versions.c.notice_id)
        .outerjoin(
            m.notice_rule_versions, m.notice_rule_versions.c.notice_id == m.notices.c.id
        )
    )
    if nid:
        query = query.where(m.split_versions.c.notice_id == nid)
    for row in connection.execute(query).mappings():
        snapshot = (
            connection.execute(
                select(m.source_snapshots).where(
                    m.source_snapshots.c.id == row["snapshot_id"]
                )
            )
            .mappings()
            .one()
        )
        notice = {
            "id": row["notice_id"],
            "url": row["url"],
            "title": row["title"],
            "kind": row["kind"],
            "rule_version": row["rule_version"],
        }
        project_split(
            connection,
            notice,
            snapshot,
            row["entries"],
            now,
            table_rewards=table_rewards,
        )


def import_reviews(connection, backup):
    entries = backup.json("discovery.json", {"entries": {}})["entries"]
    for nid, notice in entries.items():
        review = notice.get("review")
        if notice.get("existing") and backup.json("manual-split.json", {}):
            review = {
                **backup.json("manual-split.json"),
                "snapshot": (
                    backup.json("activity-source.json") or backup.json("summary.json")
                )["snapshot"],
            }
        if not review:
            continue
        sid = connection.scalar(
            select(m.source_snapshots.c.id).where(
                m.source_snapshots.c.notice_id == nid,
                m.source_snapshots.c.filename == review["snapshot"],
            )
        )
        if sid:
            values = {
                "notice_id": nid,
                "snapshot_id": sid,
                "entries": review.get("entries", []),
            }
            connection.execute(
                insert(m.imported_split_reviews)
                .values(**values)
                .on_conflict_do_update(
                    index_elements=[m.imported_split_reviews.c.notice_id], set_=values
                )
            )
