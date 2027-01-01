"""Pure infographic content rules and append-only maintainer settings."""

from datetime import datetime

from fastapi import HTTPException
from sqlalchemy import select

from app import models as m
from app.activity_titles import activity_title
from app.infographic_content import (
    condition_text,
    daily_offers,
    period_label,
    reward_rows,
)
from app.infographic_documents import resolve_settings, saved_content, snapshot
from app.infographic_palettes import foreground
from app.infographic_prefill import (
    EMPTY,
    candidate_limits,
    default_rewards,
    page_rewards,
    qualifications,
)
from app.infographic_prefill import facts as method_facts
from app.infographic_svg import OVERFLOW, automatic_marks, render_infographic
from app.periods import TAIPEI

FIELD_LIMITS = {
    "big_number": ("大數字", 8),
    "number_label": ("數字說明", 12),
    "advice": ("一句話建議", 40),
}


def reward_choices(note):
    rows = reward_rows(note)
    if rows or any(
        (view.get("dated") or {}).get("groups")
        for view in note["display"]["methods"].values()
    ):
        return rows
    return page_rewards(note)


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


def project_infographic(note, values, *, now=None):
    document = values.get("document")
    if document:
        values = {**values, **document["settings"]}

    def facts(label):
        return [
            text
            for method in note["methods"]
            for text in method_facts(note["display"]["methods"][method["id"]], label)
        ]

    method_names = method_choices(note)
    selection = values.get("selected_methods")
    methods = (
        default_methods(note)
        if selection is None
        else [name for name in method_names if name in selection]
    )
    now = now or datetime.now(TAIPEI)
    days, common = daily_offers(note, now)
    steps = list(dict.fromkeys(facts("步驟")))
    if selection is not None and methods and selection != default_methods(note):
        steps = [activity_title(name) for name in methods]
    choices = reward_choices(note)
    for row in choices:
        row["label"] = condition_text(row, values.get("formats", {}))
        if row["label"]:
            row["group"] = " · ".join(filter(None, [row["label"], row["group"]]))
    selected = values.get("selected_rewards", [])
    known = {c["key"] for c in choices}
    free = [c for c in choices if not c["paid"]]
    rewards = (
        [c for c in choices if c["key"] in selected]
        if selected or values.get("explicit_rewards")
        else default_rewards(choices)
    )
    # An unqualified catalog echo of the title carries no reward information.
    if (
        not selected
        and not values.get("explicit_rewards")
        and len(choices) == 1
        and "original" not in choices[0]
    ):
        only = choices[0]
        if (
            not only["source"]
            and not only["condition"]
            and not only["quantity"]
            and only["name"] == note["title"]
        ):
            rewards = []
    rewards = [dict(row) for row in rewards]
    for row in rewards:
        edit = values.get("reward_edits", {}).get(row["key"], {})
        if "original" in row or not row["condition"].isdecimal():
            row["label"] = edit.get("condition", row["label"]).strip()
        row["name"] = edit.get("name", row["name"]).strip()
        if edit.get("image"):
            row["image"] = edit["image"]
    rewards = [r for r in rewards if r["name"]][:5]
    auto_rewards = not selected and not values.get("explicit_rewards") and not document
    eligibility = facts("參加資格")
    eligibility.extend(
        r["text"]
        for r in note["display"]["summary_rows"]
        if r["label"] in {"參加資格", "版本共用資格"}
    )
    requirements = qualifications(eligibility)
    limit_choices = candidate_limits(facts("限制"), requirements)
    limits = values.get("limits", limit_choices[:3])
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
    data = {
        "title": activity_title(note["title"]),
        "requirements": values.get("requirements", requirements),
        "periods": periods,
        "date": period_label(periods),
        "level": "",  # Previous readers still access this snapshot key.
        "days": days,
        "common": common,
        "theme": values.get("theme", "over"),
        "extra": values.get("extra", []),
        "steps": [s for s in steps if s.strip()][:3],
        "limits": limits,
        "choices": choices,
        "method_choices": method_names,
        "checked_methods": default_methods(note) if selection is None else selection,
        "stale_methods": [
            name for name in (selection or []) if name not in method_names
        ],
        "stale": [k for k in selected if k not in known],
        **{key: values.get(key, "") for key in FIELD_LIMITS},
    }
    for key in ("title", "date", "level", "steps"):
        if key in values:
            data[key] = values[key]
    data["steps"] = [step for step in data["steps"] if step.strip()]
    if values.get("offers"):
        for day in days:
            key = day["date"].isoformat()
            if key in values["offers"]:
                day["offers"] = values["offers"][key]
    if "common" in values:
        data["common"] = values["common"]
    data["common"] = [s for s in data["common"] if s.strip()]
    for key in ("requirements", "limits"):
        data[key] = [s for s in data[key] if s.strip()]
    limits = data["limits"]
    if "palette" in values:
        data["palette"] = values["palette"]
    data["limit_choices"] = limit_choices
    data.update(reward_summary(choices, free, rewards))
    if document:
        frozen = saved_content(data, document, now)
        if "marks" not in document["snapshot"]:
            old = document["snapshot"].get("eligibility", "")
            frozen["requirements"] = old.split("；") if old else []
            frozen["marks"] = automatic_marks(frozen)
        return frozen

    # The first nonempty row is the card heading. Keep body text in its own rows
    # even when the editor leaves the optional heading blank.
    extra = data["extra"]
    if extra and not extra[0].strip() and any(s.strip() for s in extra):
        data["extra"] = ["補充", *extra[1:]]
    color = values.get("mark_color", "FFE066").upper()
    auto_limits = "limits" not in values
    while True:
        data["marks"] = automatic_marks(
            data, values.get("mark_edits", {}), values.get("steps")
        )
        data["marks"].update(color=color, ink=foreground(color).upper())
        if not ((auto_limits and limits) or (auto_rewards and rewards)):
            break
        if OVERFLOW not in render_infographic(data).issues():
            break
        if auto_limits and len(limits) > 1:
            limits.pop()
        elif auto_rewards and len(rewards) > 3:
            rewards.pop()
        elif auto_limits and limits:
            limits.pop()
        else:
            rewards.pop()
        data.update(reward_summary(choices, free, rewards))
    return data


def reward_summary(choices, free, rewards):
    rewards = [dict(row) for row in rewards]
    title = "可以拿什麼"
    remaining = len(choices) - len(rewards)
    footer = f"還有 {remaining} 項獎勵" if remaining else ""
    if len(free) < len(choices):
        mixed = any(r["paid"] for r in rewards)
        if not mixed:
            title += "（免費）"
        left = len(free) - sum(not r["paid"] for r in rewards)
        counts = [(left, "免費"), (remaining - left, "付費通行證")]
        footer = (
            "還有 "
            + "、".join(f"{count} 項{kind}獎勵" for count, kind in counts if count)
            if remaining
            else ""
        )
        for row in rewards:
            row["recipient"] = (row["paid"] or "免費") if mixed else ""
    for row in rewards:
        if row["recipient"]:
            row["label"] += f"（{row['recipient']}）"
    return dict(
        rewards=rewards, remaining=remaining, reward_title=title, reward_footer=footer
    )


def version_history(connection, activity_id, *, latest_only=False):
    return [
        dict(row)
        for row in connection.execute(
            select(m.infographic_versions)
            .where(m.infographic_versions.c.activity_id == activity_id)
            .order_by(m.infographic_versions.c.id.desc())
            .limit(1 if latest_only else None)
        ).mappings()
    ]


def empty_values():
    return {
        **dict.fromkeys(FIELD_LIMITS, ""),
        "selected_rewards": [],
        "selected_methods": None,
    }


def draft_version(connection, note, form, history, *, now=None):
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
        values["document"] = target.get("document")
    elif value("action") == "save":
        values = {}
        for key, (label, limit) in FIELD_LIMITS.items():
            raw = value(key)
            if len(raw) > limit:
                raise HTTPException(400, f"{label}最多 {limit} 字")
            if any(ord(c) < 32 and c not in "\n\t\r" for c in raw):
                raise HTTPException(400, f"{label}含不支援的控制字元")
            values[key] = raw if "settings" in form else raw.strip()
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
        previous = (history[0].get("document") if history else None) or {}
        try:
            settings, palette = resolve_settings(
                connection, form.get("settings", [None])[0], previous
            )
        except ValueError as error:
            raise HTTPException(400, str(error)) from None
        if set(settings["reward_edits"]) - allowed:
            raise HTTPException(400, "獎勵不屬於這個活動，請重新載入頁面")
        if any(
            edit.get("image") and k not in selected
            for k, edit in settings["reward_edits"].items()
        ) and settings.get("explicit_rewards"):
            raise HTTPException(400, "請先勾選要放圖的獎勵")
        data = project_infographic(
            note, {**values, **settings, "palette": palette}, now=now
        )

        values["document"] = {"settings": settings, "snapshot": snapshot(data, palette)}
    else:
        raise HTTPException(400, "不合法的懶人包操作")
    return values


def save_version(connection, note, form, history, *, now=None):
    values = draft_version(connection, note, form, history, now=now)
    latest = history[0] if history else {}
    if form.get("action") == ["save"] and latest.get("document"):
        # Ignore only the date-dependent emphasis when comparing saved cards.
        def comparable(version):
            saved = version["document"]
            frozen = saved["snapshot"]
            days = [
                {k: v for k, v in day.items() if k != "state"} for day in frozen["days"]
            ]
            return (
                {**frozen, "days": days},
                saved["settings"],
                version["selected_methods"],
                version["selected_rewards"],
            )

        if comparable(latest) == comparable(values):
            return
    if "base_version" in form and form["base_version"] != [str(latest.get("id", ""))]:
        raise HTTPException(409, "其他分頁已儲存新版，請先核對修改紀錄。")
    return connection.scalar(
        m.infographic_versions.insert()
        .values(activity_id=note["id"], **values)
        .returning(m.infographic_versions.c.id)
    )
