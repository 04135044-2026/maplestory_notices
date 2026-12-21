"""Read-only projections for assistant tools; independent of the MCP SDK."""

import json
from datetime import timedelta

from app.notes import activity_note
from app.overview import group_state
from app.periods import database_timelines
from app.qa_evidence import evidence
from app.search import search_catalog
from app.summary_tables import model_block_text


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
        )
    }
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

    for key in ("eligibility", "shared_eligibility"):
        value = note.get(key)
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
    result["originals"] = list(originals.values())
    if method_id is None and len(json.dumps(result, ensure_ascii=False)) > 12000:
        result.pop("originals")
        result["methods"] = [
            {k: m[k] for k in ("id", "title", "state", "periods")}
            for m in result["methods"]
        ]
        result["message"] = "內容超過 12,000 字，請帶 method_id 查詢完整方法"
    return result


def get_activity(connection, activity_id, method_id=None, *, now):
    return compact_note(activity_note(connection, activity_id, now=now), method_id)


def search_activities(connection, query="", include_ended=False, *, now):
    if len(query) > 500:
        raise ValueError("搜尋文字最多 500 字")
    query = query.strip()
    rows = search_catalog(connection, query, now=now, include_watches=False)
    ended = sum(r["state"] == "已結束" for r in rows)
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
            if include_ended or m["state"] != "已結束"
        ]
        for e in evidence(connection, methods=targets):
            for b in e["blocks"]:
                pos = b["text"].casefold().find(query.casefold())
                if pos >= 0:
                    aid = e["activity_id"]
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
            "title": note["title"],
            "state": group_state(matches),
            "periods": note["periods"],
            "eligibility": (note.get("eligibility") or {}).get("text"),
            "official_url": note["official_url"],
            "notice_title": matches[0]["source_title"],
        }
        if query:
            rewards = [r for r in matches if r["reward"]]
            item["matches"] = [
                {
                    "method_id": r["method_id"],
                    "method_title": r["method_title"],
                    "state": r["state"],
                    "reward": r["reward"],
                }
                for r in matches
                if not r["reward"]
            ] + [
                {
                    "method_id": r["method_id"],
                    "method_title": r["method_title"],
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
        "ended_count": ended,
        "omitted_activities": max(0, len(groups) - len(items)),
        "message": "請改用較短的名稱或類別詞"
        if not items
        else f"另有 {ended} 個已結束",
    }


def list_deadlines(connection, days=14, *, now):
    if not 1 <= days <= 90:
        raise ValueError("days 必須為 1～90")
    timelines = database_timelines(connection)
    rows = search_catalog(connection, now=now, include_watches=False, for_display=True)
    result, unknown, permanent = [], [], 0
    limit = now + timedelta(days=days)
    for a in rows:
        aid = a["activity_id"]
        base = timelines.get((aid, None), {})
        if base.get("participation", {}).get("permanent"):
            permanent += 1
            continue
        if a["state"] == "時間待確認":
            unknown.append({"id": aid, "title": a["activity_title"]})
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
                                "title": row["method_title"] or a["activity_title"],
                                "state": row["state"],
                                "kind": label,
                                "date": point["date"],
                                "exact": exact,
                                "time_note": "時刻未載明" if exact is None else "",
                            }
                        )
    result.sort(
        key=lambda r: (
            r["date"],
            r["exact"] if r["exact"] is not None else float("inf"),
        )
    )
    return {"deadlines": result, "unknown": unknown, "permanent_count": permanent}
