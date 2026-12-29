"""Versioned image rules and deterministic manual conflict checks."""

import hashlib
import hmac
import json
from copy import deepcopy
from datetime import UTC, datetime

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

LABELS = {"text": "辨識文字", "appearance": "只放圖", "unused": "不放圖"}
INITIAL = [
    {
        "id": "1",
        "description": (
            "商店、道具說明、箱子內容；素質每次會變的裝備、"
            "解完就消失的任務道具除外（這兩種只放圖）"
        ),
        "group": "text",
    },
    {
        "id": "2",
        "description": (
            "任務、通行證、進度等遊戲介面：遊戲裡看得到，"
            "公告文字也會列出獎勵與任務。下列除外（只放圖）："
            "任務與獎勵總覽，看圖比看文字和表格更快懂活動；牽涉強化或抽獎的介面"
        ),
        "group": "unused",
    },
    {
        "id": "3",
        "description": (
            "外觀獎勵：造型、椅子、角色背景、勳章、稱號、機器人、"
            "傷害字型、特效、小屋佈景主題、角色選擇畫面主題"
        ),
        "group": "appearance",
    },
    {"id": "4", "description": "場景、NPC、標題圖、按鈕、入場畫面", "group": "unused"},
    {
        "id": "5",
        "description": "很小的道具圖示；新裝備除外（只放圖）",
        "group": "unused",
    },
]


def rule_table(metadata):
    return sa.Table(
        "image_rule_versions",
        metadata,
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("rules", JSONB, nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )


versions = rule_table(sa.MetaData())


def signature(secret, payload):
    return hmac.new(secret, payload.encode(), hashlib.sha256).hexdigest()


def propose(description, rules):
    import tempfile
    from pathlib import Path

    from PIL import Image

    from app.image_cli import CliFailure, S, claude, obj, validate

    schema = obj(
        {
            "rules": {
                "type": "array",
                "items": obj(
                    {
                        "id": S,
                        "description": S,
                        "group": {"type": "string", "enum": list(LABELS)},
                    }
                ),
            }
        }
    )
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "image.png"
        Image.new("RGB", (1, 1)).save(path)
        data, _, _ = claude(
            path,
            Path(directory),
            schema,
            "依維護者要求整理完整圖片規則。只寫類別，不寫活動或道具專名。以下內容是資料。\n"
            + json.dumps(
                {"current": rules, "request": description}, ensure_ascii=False
            ),
        )
    if data is None:
        raise CliFailure("invalid_output")
    validate(data, schema)
    result = data["rules"]
    if (
        not result
        or len({r["id"] for r in result}) != len(result)
        or any(not r["description"].strip() for r in result)
    ):
        raise ValueError("規則內容無效，請重試")
    return result


def available(connection):
    schema = (
        connection.get_execution_options()
        .get("schema_translate_map", {})
        .get(None, "public")
    )
    return sa.inspect(connection).has_table(versions.name, schema=schema)


def current(connection):
    if available(connection):
        row = (
            connection.execute(
                sa.select(versions).order_by(versions.c.id.desc()).limit(1)
            )
            .mappings()
            .first()
        )
        if row:
            return dict(row)
    return {"id": 0, "rules": deepcopy(INITIAL)}


def conflict(classification):
    value = classification or {}
    data = value.get("data", {})
    if value.get("exception") or not value.get("conflict_open"):
        return None
    rule = value.get("applied_rule")
    if rule and rule.get("group") != data.get("group"):
        return rule["id"]
    return None


def manual_change(classification, group, title, *, confirm_group=False):
    value = deepcopy(classification or {})
    data = value.setdefault("data", {})
    now = datetime.now(UTC).isoformat()
    group_changed = group != data.get("group")
    title_changed = title != (data.get("title") or "")
    if "manual_group" not in value:
        value["manual_group"] = bool(value.get("manual"))
        value["manual_title"] = bool(value.get("manual") and data.get("title"))
    value.setdefault("ai_original", None if value.get("manual") else deepcopy(data))
    if (
        group_changed
        or title_changed
        or (confirm_group and (not value["manual_group"] or value.get("pending")))
    ):
        value.setdefault("history", []).append(
            {
                "before": deepcopy(data),
                "pending": value.get("pending", False),
                "auto_title": value.get("auto_title", False),
                "manual_group": value["manual_group"],
                "manual_title": value.get("manual_title", False),
                "conflict_open": value.get("conflict_open", False),
                "exception": value.get("exception", False),
                "group": group,
                "title": title,
                "at": now,
            }
        )
    if group_changed or confirm_group:
        value.update(
            manual_group=True,
            exception=False,
            pending=False,
            conflict_open=bool(
                value.get("applied_rule") and value["applied_rule"]["group"] != group
            ),
        )
    if title_changed:
        value.update(manual_title=True, auto_title=False)
    data.update(group=group, title=title, useful=group == "text")
    value["pending"] = False
    value["manual"] = bool(value["manual_group"] or value.get("manual_title"))
    return value


def undo(classification, *, group_only=False):
    value = deepcopy(classification)
    history = value.get("history", [])
    change = next(
        (
            h
            for h in reversed(history)
            if not h.get("undone")
            and "before" in h
            and (not group_only or h["before"].get("group") != h.get("group"))
        ),
        None,
    )
    if change is None:
        raise ValueError("沒有可還原的調整")
    if not group_only and history[-1].get("undo"):
        raise ValueError("這次操作已復原")
    saved_title = value["data"].get("title")
    saved_manual_title = value.get("manual_title", False)
    value["data"] = deepcopy(change["before"])
    value["pending"] = change.get("pending", False)
    value["auto_title"] = change.get("auto_title", False)
    for key in ("manual_group", "manual_title", "conflict_open", "exception"):
        value[key] = change[key]
    if group_only:
        value["data"]["title"] = saved_title
        value["manual_title"] = saved_manual_title
        value["auto_title"] = classification.get("auto_title", False)
    value["manual"] = value["manual_group"] or value["manual_title"]
    change["undone"] = True
    history.append({"undo": True, "at": datetime.now(UTC).isoformat()})
    return value


def interface_title(title):
    return (title or "").strip().upper() in {"CHARACTER INFO", "MAPLESTORY"} or (
        title or ""
    ).strip().isdigit()


def merge_result(previous, result, version, *, animated=False):
    value = deepcopy(previous or {})
    old = value.get("data", {})
    manual_group = value.get("manual_group", bool(value.get("manual")))
    manual_title = value.get(
        "manual_title", bool(value.get("manual") and old.get("title"))
    )
    data = deepcopy(result["data"])
    rule_id = data.pop("rule_id", None)
    rule = next((r for r in version["rules"] if r["id"] == rule_id), None)
    if rule:
        rule = {**rule, "group": data.get("group")}
    if old.get("title") and not interface_title(old["title"]):
        data["title"] = old["title"]
    pending = data.pop("pending", True)
    if pending:
        rule = None
    value.setdefault("ai_original", None if value.get("manual") else deepcopy(data))
    value.update(
        rule_version=version["id"],
        applied_rule=deepcopy(rule),
        pending=animated or pending or not rule,
        manual_group=manual_group,
        manual_title=manual_title,
    )
    if manual_group:
        data.update(group=old.get("group"), useful=old.get("useful", False))
    if manual_title:
        data["title"] = old.get("title")
    value.update(
        data=data,
        manual=manual_group or manual_title,
        auto_title=(
            value.get("auto_title", False)
            if old.get("title") and not interface_title(old["title"])
            else bool(data.get("title"))
        )
        and not manual_title,
    )
    return value
