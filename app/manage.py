"""Validate personal edit actions against one current management projection."""

from fastapi import HTTPException

from app.corrections import FIELDS, append_version


def apply_edit(connection, note, form):
    def value(key):
        return form.get(key, [""])[0]

    mid, field, action = value("method_id") or None, value("field"), value("action")
    if field not in FIELDS or action not in {"save", "remove", "confirm", "restore"}:
        raise HTTPException(400, "不合法的修正欄位或操作")
    methods = {method["id"]: method for method in note["management"]["methods"]}
    if mid in methods:
        method = methods[mid]
        entry = next(f for f in method["fields"] if f["key"] == field)
        latest, baseline = entry["latest"], entry["current"]
        title = method["title"]
    else:
        orphan = next(
            (
                v
                for v in note["management"]["orphans"]
                if v["method_id"] == mid and v["field"] == field
            ),
            None,
        )
        if action != "remove" or orphan is None:
            raise HTTPException(
                404 if action in {"remove", "restore"} else 400,
                "找不到可操作的修正，或方法不屬於這個活動的目前版本",
            )
        latest, baseline, title = orphan, orphan["baseline"], orphan["method_title"]
    if action == "save":
        content = value("text").strip()
        if not content or len(content) > 4000:
            raise HTTPException(400, "修正內容需為 1–4000 字，不能只有空白")
    elif action == "restore":
        try:
            version_id = int(value("version_id"))
        except ValueError:
            raise HTTPException(404, "找不到這個修正版本") from None
        target = next((v for v in entry["history"] if v["id"] == version_id), None)
        if target is None:
            raise HTTPException(404, "找不到這個修正版本")
        content = target["text"]
    else:
        if not latest or not latest["text"]:
            raise HTTPException(404, "找不到已保存的個人修正")
        content = "" if action == "remove" else latest["text"]
    append_version(connection, note["id"], mid, field, action, content, baseline, title)
    return mid
