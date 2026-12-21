"""Pure infographic content rules and append-only maintainer settings."""

import json

from fastapi import HTTPException
from sqlalchemy import select

from app import models as m
from app.activity_titles import activity_title

FIELD_LIMITS = {
    "big_number": ("大數字", 8),
    "number_label": ("數字說明", 12),
    "advice": ("一句話建議", 40),
}
EMPTY = {"", "未載明／待確認", "公告未載明"}


def reward_key(method, name, group):
    return json.dumps(
        [method, name, group or ""], ensure_ascii=False, separators=(",", ":")
    )


def reward_choices(note):
    """Keep method order, then the shared reader's official reward order."""
    result, seen = [], set()
    for method in note["methods"]:
        manual = [f for f in method["facts"] if f["label"] == "獎勵" and f["manual"]]
        rows = (
            [
                {"name": line, "quantity": None, "group_name": ""}
                for fact in manual
                for line in fact["text"].splitlines()
                if line.strip()
            ]
            if manual
            else [r for r in note["rewards"] if r["method_id"] == method["id"]]
        )
        for row in rows:
            key = reward_key(method["title"], row["name"], row["group_name"])
            if key in seen:
                continue
            seen.add(key)
            result.append(
                {
                    "key": key,
                    "method": activity_title(method["title"]),
                    "name": row["name"],
                    "group": row["group_name"] or "",
                    "quantity": row["quantity"],
                }
            )
    return result


def method_choices(note):
    return list(
        dict.fromkeys(
            m["title"] for m in note["methods"] if m["title"] != note["title"]
        )
    )


def default_methods(note):
    return [
        name
        for name in method_choices(note)
        if not any(word in name for word in ("共同", "注意事項", "缺漏", "僅出現名稱"))
    ]


def project_infographic(note, values):
    def facts(label):
        return [
            f["text"]
            for method in note["methods"]
            for group in note["display"]["methods"][method["id"]]["groups"]
            if group["label"] == label
            for f in group["facts"]
            if f["text"].strip() not in EMPTY
        ]

    method_names = method_choices(note)
    selection = values.get("selected_methods")
    methods = (
        default_methods(note)
        if selection is None
        else [name for name in method_names if name in selection]
    )
    steps = (
        [activity_title(name) for name in methods]
        if len(methods) >= 2
        else facts("步驟")
    )
    if len(steps) > 4:
        steps = [*steps[:3], f"＋{len(steps) - 3} 步"]
    choices = reward_choices(note)
    selected = values.get("selected_rewards", [])
    known = {c["key"] for c in choices}
    # Explicit but now stale selections must never silently become the defaults.
    rewards = [c for c in choices if c["key"] in selected]
    if not selected:
        seen = set()
        for choice in choices:
            if choice["name"] not in seen:
                rewards.append(choice)
                seen.add(choice["name"])
            if len(rewards) == 3:
                break
    periods = []
    for kind in ("participation", "claim"):
        candidates = [
            p["text"]
            for p in note["periods"]
            if p["kind"] == kind and p["text"].strip() not in EMPTY
        ]
        if not candidates:
            candidates = [
                p["text"]
                for method in note["methods"]
                for p in method["periods"]
                if p["kind"] == kind and p["text"].strip() not in EMPTY
            ]
        if candidates:
            periods.append(
                {
                    "label": "參加" if kind == "participation" else "領獎",
                    "text": "／".join(dict.fromkeys(candidates)),
                }
            )
    eligibility = facts("參加資格")
    if not eligibility:
        eligibility = [
            r["text"]
            for r in note["display"]["summary_rows"]
            if r["label"] in {"參加資格", "版本共用資格"}
        ]
    return {
        "title": activity_title(note["title"]),
        "eligibility": "；".join(dict.fromkeys(eligibility)),
        "periods": periods,
        "steps": steps,
        "rewards": rewards[:5],
        "remaining": len(choices) - len(rewards[:5]),
        "limits": facts("限制")[:2],
        "choices": choices,
        "method_choices": method_names,
        "checked_methods": default_methods(note) if selection is None else selection,
        "stale_methods": [
            name for name in (selection or []) if name not in method_names
        ],
        "stale": [k for k in selected if k not in known],
        **{key: values.get(key, "") for key in FIELD_LIMITS},
    }


def version_history(connection, activity_id):
    return [
        dict(row)
        for row in connection.execute(
            select(m.infographic_versions)
            .where(m.infographic_versions.c.activity_id == activity_id)
            .order_by(m.infographic_versions.c.id.desc())
        ).mappings()
    ]


def empty_values():
    return {
        **dict.fromkeys(FIELD_LIMITS, ""),
        "selected_rewards": [],
        "selected_methods": None,
    }


def save_version(connection, note, form, history):
    def value(key):
        return form.get(key, [""])[0]

    if value("action") == "restore":
        target = next((v for v in history if str(v["id"]) == value("version_id")), None)
        if target is None:
            raise HTTPException(404, "找不到這個懶人包版本")
        values = {
            k: target[k]
            for k in (*FIELD_LIMITS, "selected_rewards", "selected_methods")
        }
    elif value("action") == "save":
        values = {}
        for key, (label, limit) in FIELD_LIMITS.items():
            raw = value(key)
            if len(raw) > limit:
                raise HTTPException(400, f"{label}最多 {limit} 字")
            if any(ord(c) < 32 and c not in "\n\t\r" for c in raw):
                raise HTTPException(400, f"{label}含不支援的控制字元")
            values[key] = raw.strip()
        selected = list(dict.fromkeys(form.get("selected_rewards", [])))
        if len(selected) > 5:
            raise HTTPException(400, "重點獎勵最多勾選 5 項")
        # Previously saved stale identities may be retained or removed, never invented.
        allowed = {r["key"] for r in reward_choices(note)} | set(
            history[0]["selected_rewards"] if history else []
        )
        if any(k not in allowed for k in selected):
            raise HTTPException(400, "獎勵不屬於這個活動，請重新載入頁面")
        values["selected_rewards"] = selected
        methods = list(dict.fromkeys(form.get("selected_methods", [])))
        allowed_methods = set(method_choices(note)) | set(
            (history[0].get("selected_methods") or []) if history else []
        )
        if any(name not in allowed_methods for name in methods):
            raise HTTPException(400, "步驟方法不屬於這個活動，請重新載入頁面")
        values["selected_methods"] = methods
    else:
        raise HTTPException(400, "不合法的懶人包操作")
    connection.execute(
        m.infographic_versions.insert().values(activity_id=note["id"], **values)
    )
