"""Read-only projections for assistant tools; independent of the MCP SDK."""

import json
from datetime import datetime, timedelta

from app.activity_titles import activity_title
from app.note_display import rule_eligibility
from app.notes import activity_note
from app.overview import group_state
from app.periods import TAIPEI, database_timelines
from app.qa_evidence import evidence
from app.search import search_catalog
from app.summary_tables import model_block_text


def qualification(sources, preferred_source_ids=()):
    for prefix in ("活動資格", "參與資格", "挑戰資格"):
        value = rule_eligibility(
            sources, prefix=prefix, preferred_source_ids=preferred_source_ids
        )
        if value:
            return value
    return None


def public_times(value):
    if isinstance(value, list):
        return [public_times(v) for v in value]
    if isinstance(value, dict):
        return {
            k: datetime.fromtimestamp(v / 1000, TAIPEI).isoformat()
            if k == "exact" and isinstance(v, (int, float))
            else public_times(v)
            for k, v in value.items()
        }
    return value


def compact_note(note, method_id=None):
    if note is None:
        raise ValueError("找不到活動")
    methods = [m for m in note["methods"] if method_id is None or m["id"] == method_id]
    if method_id is not None and not methods:
        raise ValueError("找不到活動方法")
    result = {
        k: note.get(k)
        for k in (
            "id",
            "title",
            "state",
            "periods",
            "official_url",
            "needs_reanalysis",
            "related_notices",
            "announcement_period",
        )
    }
    result["announcement_period_note"] = "整篇公告的期間，不等於活動期限"
    result["title"] = activity_title(result["title"])
    result["announcement_period"] = public_times(result["announcement_period"])
    originals = {}

    def source(s):
        if not s:
            return None
        sid = s["source_id"]
        originals[sid] = {
            "source_id": sid,
            "text": model_block_text(s).replace("〔同格〕", ""),
        }
        return sid

    activity_sources = []
    activity_own = set()
    for method in note["methods"]:
        activity_sources.extend(
            method.get("rule_sources") or method.get("originals", [])
        )
        activity_own.update(method.get("own_source_ids", []))
    activity_rule = qualification(activity_sources, preferred_source_ids=activity_own)
    for key in ("eligibility", "shared_eligibility"):
        value = (
            (note.get(key) or activity_rule) if key == "eligibility" else note.get(key)
        )
        result[key] = (
            {"text": value["text"], "source_id": source(value.get("evidence"))}
            if value
            else None
        )
    result["makeup"] = [
        {"text": v["text"], "source_id": source(v.get("evidence"))}
        for v in note.get("makeup", [])
        if v
    ]
    result["methods"] = []
    for m in methods:
        row = {
            k: m.get(k)
            for k in (
                "id",
                "title",
                "state",
                "periods",
                "missing_information",
                "summary_status",
            )
        }
        own = m.get("own_source_ids", [])
        row["title"] = activity_title(row["title"])
        method_qualification = qualification(
            m.get("rule_sources") or m.get("originals", []), preferred_source_ids=own
        )
        condition = rule_eligibility(
            [v for v in m.get("rule_sources", []) if v["source_id"] in own],
            prefix="參加條件",
        )
        value = method_qualification
        facts = [f for f in m["facts"] if f["label"] == "參加資格"]
        if not value and facts:
            value = {
                "text": "\n".join(f["text"] for f in facts),
                "evidence": facts[0].get("evidence"),
            }
        row["eligibility"] = (
            {
                "text": "\n".join(v["text"] for v in (value, condition) if v),
                "source_id": source(value.get("evidence")) if value else None,
            }
            if value or condition
            else {"text": "原文未單獨載明，請看活動資格", "source_id": None}
        )
        row["facts"] = [
            {
                "text": f["text"],
                "label": f["label"],
                "source_ids": [
                    source(s) for s in f.get("evidences", [f.get("evidence")]) if s
                ],
                "origin": "個人修正，非官方" if f.get("manual") else "官方資料摘要",
            }
            for f in m["facts"]
        ]
        row["original_ids"] = [source(s) for s in m.get("originals", [])]
        if m.get("has_images") or any(
            m["id"] in s.get("method_ids", []) for s in note.get("original_images", [])
        ):
            row["image_notice"] = "部分內容只有圖片，請看官方公告"
        result["methods"].append(row)
    qualifications = []
    seen = set()
    for method in result["methods"]:
        value = method["eligibility"]
        if (
            value["text"] not in {"原文未單獨載明，請看活動資格", "原文未載明"}
            and value["text"] not in seen
        ):
            seen.add(value["text"])
            qualifications.append(f"{method['title']}：{value['text']}")
    if qualifications:
        result["eligibility"] = {"text": "\n".join(qualifications), "source_id": None}
    elif not result.get("eligibility"):
        result["eligibility"] = result.get("shared_eligibility") or {
            "text": "原文未載明",
            "source_id": None,
        }
    if result["eligibility"]["text"] == "原文未載明":
        for method in result["methods"]:
            if method["eligibility"]["source_id"] is None:
                method["eligibility"]["text"] = "原文未載明"
    result["originals"] = list(originals.values())
    if method_id is None and len(json.dumps(result, ensure_ascii=False)) > 12000:
        result.pop("originals")
        result["methods"] = [
            {k: m[k] for k in ("id", "title", "state", "periods", "eligibility")}
            for m in result["methods"]
        ]
        result["message"] = "內容超過 12,000 字，請帶 method_id 查詢完整方法"
    return result


def get_activity(connection, activity_id, method_id=None, *, now):
    result = compact_note(activity_note(connection, activity_id, now=now), method_id)
    image_blocks = [
        b
        for context in evidence(
            connection,
            activity_id=activity_id if method_id is None else None,
            methods=[{"activity_id": activity_id, "method_id": method_id}],
        )
        for b in context["blocks"]
        if "image_reference" in b
    ]
    if image_blocks:
        from app.image_evidence import public_contexts

        result["image_text"] = public_contexts([{"blocks": image_blocks}])[0]["blocks"]
    if not result["announcement_period"]:
        row = next(
            (
                r
                for r in search_catalog(connection, now=now, include_watches=False)
                if r["activity_id"] == activity_id
            ),
            None,
        )
        if row:
            result["announcement_period"] = public_times(row.get("announcement_period"))
    return result


def own_sources(connection):
    """Load current method ownership without rendering candidate notes."""
    if connection is None:
        return {}
    import sqlalchemy as sa

    from app import models as m

    v, a, b = m.activity_versions, m.activities, m.method_blocks
    query = (
        sa.select(b.c.activity_id, b.c.method_id, b.c.source_id)
        .join(v, v.c.id == b.c.activity_version_id)
        .join(
            a,
            sa.and_(
                a.c.id == v.c.activity_id,
                a.c.snapshot_id == v.c.snapshot_id,
                a.c.source_fingerprint == v.c.source_fingerprint,
                a.c.result_fingerprint == v.c.result_fingerprint,
            ),
        )
        .where(b.c.role == "own")
    )
    result = {}
    for aid, mid, sid in connection.execute(query):
        result.setdefault((aid, mid), set()).add(sid)
    return result


def search_activities(connection, query="", include_ended=False, *, now):
    if len(query) > 500:
        raise ValueError("搜尋文字最多 500 字")
    query = query.strip()
    rows = search_catalog(connection, query, now=now, include_watches=False)
    ended_ids = {r["activity_id"] for r in rows if r["state"] == "已結束"}
    ended_rows = sum(r["state"] == "已結束" for r in rows)
    rows = [r for r in rows if r["state"] != "已結束" or (query and include_ended)]
    groups = {}
    for r in rows:
        groups.setdefault(r["activity_id"], []).append(r)
    mentions = {}
    if query:
        all_rows = search_catalog(
            connection, now=now, include_watches=False, for_display=True
        )
        targets = [
            {"activity_id": r["activity_id"], "method_id": m["method_id"]}
            for r in all_rows
            if r["activity_id"] not in groups
            for m in r.get("overview_methods", [])
        ]
        ownership = own_sources(connection)
        for e in evidence(connection, methods=targets):
            aid = e["activity_id"]
            own = ownership.get((aid, e["method_id"]), set())
            for b in e["blocks"]:
                if b["source_id"] not in own:
                    continue
                pos = b["text"].casefold().find(query.casefold())
                if pos >= 0:
                    aid = e["activity_id"]
                    activity = next(r for r in all_rows if r["activity_id"] == aid)
                    if activity["state"] == "已結束":
                        ended_ids.add(aid)
                        if not include_ended:
                            continue
                    mentions[aid] = b["text"][
                        max(0, pos - 160) : pos + len(query) + 160
                    ]
                    groups[aid] = [next(r for r in all_rows if r["activity_id"] == aid)]
                    break
    items = []
    for aid, matches in list(groups.items())[: 20 if query else None]:
        note = activity_note(connection, aid, now=now)
        item = {
            "id": aid,
            "title": activity_title(note["title"]),
            "state": group_state(matches),
            "periods": note["periods"],
            "eligibility": (compact_note(note).get("eligibility") or {}).get("text"),
            "official_url": note["official_url"],
            "notice_title": matches[0]["source_title"],
        }
        if query:
            rewards = [r for r in matches if r["reward"]]
            item["matches"] = [
                {
                    "method_id": r["method_id"],
                    "method_title": activity_title(r["method_title"]),
                    "state": r["state"],
                    "reward": r["reward"],
                }
                for r in matches
                if not r["reward"]
            ] + [
                {
                    "method_id": r["method_id"],
                    "method_title": activity_title(r["method_title"]),
                    "state": r["state"],
                    "reward": r["reward"],
                }
                for r in rewards[:20]
            ]
            item["omitted_rewards"] = max(0, len(rewards) - 20)
        if aid in mentions:
            item.update(match_kind="原文提到", excerpt=mentions[aid])
        items.append(item)
    return {
        "activities": items,
        "ended_count": len(ended_ids),
        "ended_row_count": ended_rows,
        "omitted_activities": max(0, len(groups) - len(items)),
        "message": (
            f"有 {len(ended_ids)} 個已結束，可用 include_ended=true"
            if ended_ids and not include_ended
            else "已包含已結束活動"
            if include_ended and query
            else "請改用較短的名稱或類別詞"
            if not items
            else ""
        ),
    }


def list_deadlines(connection, days=14, *, now):
    if not 1 <= days <= 90:
        raise ValueError("days 必須為 1～90")
    now = now.astimezone(TAIPEI)
    timelines = database_timelines(connection)
    rows = search_catalog(connection, now=now, include_watches=False, for_display=True)
    result, unknown, permanent = [], [], []
    limit = now + timedelta(days=days)
    urls = {}
    if connection is not None:
        import sqlalchemy as sa

        from app import models as m

        urls = dict(
            connection.execute(
                sa.select(m.activities.c.id, m.notices.c.url).join(
                    m.notices, m.activities.c.notice_id == m.notices.c.id
                )
            ).all()
        )
    for a in rows:
        aid = a["activity_id"]
        base = timelines.get((aid, None), {})
        if base.get("participation", {}).get("permanent"):
            permanent.append({"id": aid, "title": activity_title(a["activity_title"])})
        if a["state"] == "時間待確認":
            unknown.append({"id": aid, "title": activity_title(a["activity_title"])})
        official = urls.get(aid)
        for row in [a, *a.get("overview_methods", [])]:
            mid = row["method_id"]
            periods = timelines.get((aid, mid), {})
            for kind, label in (("participation", "參加截止"), ("claim", "領獎截止")):
                period = periods.get(kind, {})

                def cutoffs(value):
                    return [p.get("end") for p in value.get("phases") or [value]]

                if mid and cutoffs(period) == cutoffs(base.get(kind, {})):
                    continue
                phases = period.get("phases") or [period]
                for phase in phases:
                    point = phase.get("end")
                    if not point or not point.get("date"):
                        continue
                    exact = point.get("exact")
                    valid = (
                        now.timestamp() * 1000 <= exact <= limit.timestamp() * 1000
                        if exact is not None
                        else now.date().isoformat()
                        <= point["date"]
                        <= limit.date().isoformat()
                    )
                    if valid:
                        result.append(
                            {
                                "activity_id": aid,
                                "method_id": mid,
                                "title": activity_title(
                                    row["method_title"] or a["activity_title"]
                                ),
                                "activity_title": activity_title(a["activity_title"]),
                                "method_title": activity_title(row["method_title"]),
                                "official_url": official or a.get("official_url"),
                                "state": row["state"],
                                "kind": label,
                                "date": point["date"],
                                "exact": datetime.fromtimestamp(
                                    exact / 1000, TAIPEI
                                ).isoformat()
                                if exact is not None
                                else None,
                                "time_note": "時刻未載明" if exact is None else "",
                            }
                        )
    result.sort(
        key=lambda r: (
            r["date"],
            r["exact"] if r["exact"] is not None else "~",
        )
    )
    return {
        "deadlines": result,
        "unknown": unknown,
        "permanent_count": len(permanent),
        "permanent": permanent,
        "message": "這些活動的期限可能只寫在官方原文，回答前請用 get_activity 確認",
    }


def get_maintenance_status(connection, *, now):
    import sqlalchemy as sa

    from app import models as m
    from app import summary_jobs as jobs
    from app.notice_changes import recent_changes
    from app.notice_jobs import ERROR_FIELDS

    titles = dict(
        connection.execute(sa.select(m.notices.c.id, m.notices.c.title)).all()
    )

    runs = list(
        connection.execute(
            sa.select(m.discovery_runs)
            .where(m.discovery_runs.c.checked_at <= now)
            .order_by(m.discovery_runs.c.checked_at.desc())
        ).mappings()
    )
    success = next(
        (r for r in runs if r["pages"] > 0 and not any(r.get(k) for k in ERROR_FIELDS)),
        None,
    )
    latest = next(
        (r for r in runs if r["pages"] > 0 or any(r.get(k) for k in ERROR_FIELDS)), None
    )
    update = (
        connection.execute(
            sa.select(m.notice_imports)
            .where(m.notice_imports.c.checked_at <= now)
            .order_by(
                m.notice_imports.c.checked_at.desc(), m.notice_imports.c.attempt.desc()
            )
        )
        .mappings()
        .first()
    )
    summary_work = connection.execute(
        sa.select(m.summary_jobs).where(m.summary_jobs.c.status != "done")
    ).mappings()
    work = connection.execute(
        sa.select(m.notice_jobs).where(m.notice_jobs.c.state.in_(["pending", "failed"]))
    ).mappings()

    def public(row):
        return {
            "notice_title": titles.get(row["notice_id"]),
            **{
                k: row[k]
                for k in ("notice_id", "state", "updated_at", "public_message")
            },
        }

    inventory = jobs.inventory(connection)
    changes = recent_changes(connection, now)
    safe_changes = {
        "ignored": changes["ignored"],
        "entries": [
            {
                k: r[k]
                for k in (
                    "notice_id",
                    "checked_at",
                    "is_new",
                    "title",
                    "kind",
                    "activity_count",
                    "label",
                    "needs_action",
                )
            }
            for r in changes["entries"]
        ],
    }
    return {
        "latest_update": {
            "notice_id": update["notice_id"],
            "checked_at": update["checked_at"].astimezone(TAIPEI).isoformat(),
            "outcome": update["result"].get("outcome"),
        }
        if update
        else None,
        "summary_work": [
            {
                **{
                    k: r[k]
                    for k in ("id", "notice_id", "status", "processed", "updated_at")
                },
                "notice_title": titles.get(r["notice_id"]),
                "activities": list(
                    dict.fromkeys(c["activity_name"] for c in r["contexts"])
                ),
                "methods": list(dict.fromkeys(c["method_name"] for c in r["contexts"])),
            }
            for r in summary_work
        ],
        "latest_check": latest["checked_at"].astimezone(TAIPEI).isoformat()
        if latest
        else None,
        "latest_check_message": latest["public_message"] if latest else None,
        "latest_success": success["checked_at"].astimezone(TAIPEI).isoformat()
        if success
        else None,
        "jobs": [public(r) for r in work],
        "recent_changes": safe_changes,
        "pending_drafts": get_summary_draft(connection, now=now)["drafts"],
        "needs_generation": [
            {
                k: r[k]
                for k in (
                    "activity_id",
                    "method_id",
                    "category",
                    "activity_name",
                    "method_name",
                    "notice_title",
                )
            }
            for r in inventory
            if r["category"] in {"official_updated", "not_generated"}
        ],
        "message": "這是資料庫紀錄，無法據此斷言背景程序正在執行或自動更新正常。",
    }


def get_summary_draft(connection, draft_id=None, *, now):
    import sqlalchemy as sa

    from app import models as m
    from app import summary_jobs as jobs
    from app.summary_routes import changed_lines

    pending = list(jobs.pending_drafts(connection).values())
    if draft_id is None:
        return {
            "drafts": [
                {
                    "id": d["id"],
                    "activity": d["context"].get("activity_name"),
                    "method": d["context"].get("method_name"),
                    "check_count": len(d["checks"]),
                }
                for d in pending
            ],
            "draft": None,
            "message": "只供對照；套用只能由維護者在網站進行。",
        }
    row = (
        connection.execute(
            sa.select(m.summary_drafts).where(m.summary_drafts.c.id == draft_id)
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        raise ValueError("找不到摘要草稿")
    contexts = jobs.inventory(connection, [row["context"]["notice_id"]])
    current = next((c for c in contexts if c["method_id"] == row["method_id"]), None)
    old = (
        connection.execute(
            sa.select(m.method_summaries.c.input)
            .where(m.method_summaries.c.method_id == row["method_id"])
            .order_by(
                m.method_summaries.c.created_at.desc(), m.method_summaries.c.id.desc()
            )
        )
        .scalars()
        .first()
    )
    record = row["record"]
    facts = record.get("facts", [])
    used = {bid for f in facts for bid in f.get("block_ids", [])}
    blocks = row["context"]["blocks"]
    return {
        "drafts": [],
        "draft": {
            "id": row["id"],
            "activity": row["context"].get("activity_name"),
            "method": row["context"].get("method_name"),
            "status": row["status"],
            "status_note": {
                "ready": "待審查",
                "applied": "已套用",
                "rejected": "不採用",
            }.get(row["status"], row["status"]),
            "stale": row["status"] == "ready"
            and (current is None or not jobs.matches(row, current)),
            "facts": facts,
            "checks": row["checks"],
            "originals": blocks,
            "unreferenced_originals": [b for b in blocks if b["id"] not in used],
            "changed_lines": changed_lines(old, record["input"])
            if old and record.get("input")
            else "",
            "missing_information": record.get("missing_information", ""),
        },
        "message": "只供對照；套用只能由維護者在網站進行。",
    }
