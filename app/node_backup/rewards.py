"""Extract rewards from source paragraphs, tables, and verified images."""

import re

from app.node_backup.html import digest
from app.search_terms import reward_type

CATEGORY = re.compile(
    "椅子|外觀|服裝|家具|帽子|勳章|背景|皮膚|髮型|臉型|海報|旗幟|名牌|聊天戒指"
)


def activity_rewards(item, method, images):
    ids = set(method["sourceIds"] + method.get("sharedSourceIds", []))
    sources = [
        s
        for s in item["sources"]
        if s["id"] in ids
        and (s["id"] in method["sourceIds"] or s in item.get("local", []))
    ]
    result = {}
    possible = any("可能獲得的獎勵" in s["text"] for s in sources)

    def add(
        name,
        source,
        quantity=None,
        group=None,
        context="",
        condition=None,
        verified=False,
    ):
        if not name:
            return
        category = CATEGORY.search(context) or CATEGORY.search(name)
        key = (name, group)
        value = {
            "name": name,
            "source": source,
            "quantity": quantity,
            "group": group,
            "category": category[0] if category else None,
            "condition": condition,
            "possible": False if verified else possible,
        }
        if key not in result:
            result[key] = value
        elif (
            not result[key]["condition"]
            and condition
            or not result[key]["category"]
            and value["category"]
        ):
            previous = result[key]
            result[key] = {
                **value,
                **{
                    field: value[field] if value[field] is not None else previous[field]
                    for field in ("quantity", "condition", "category")
                },
            }

    for source in sources:
        rows = source.get("rows", [])
        if rows and "Lv259以下" in rows[0] and "Lv260以上" in rows[0]:
            for row in rows[2:]:
                for index, group in enumerate(rows[0]):
                    cells = row[index * 2 : index * 2 + 2]
                    if len(cells) == 2 and re.fullmatch(r"\d+", cells[1]):
                        add(cells[0], source["id"], cells[1], group)
        elif (
            rows
            and len(rows[0]) >= 2
            and rows[0][-2] in {"獎勵", "獎勵名稱"}
            and rows[0][-1] == "數量"
        ):
            for row in rows[1:]:
                if len(row) >= 2 and re.fullmatch(r"\d+", row[-1]):
                    add(
                        row[-2],
                        source["id"],
                        row[-1],
                        context=row[-3] if len(row) >= 3 else "",
                    )
        else:
            for sentence in re.split("[。；\n]", source["text"]):
                for match in re.finditer(
                    r"(可(?:追加)?(?:領取|獲得)|並獲得|會獲得|取得)([^。「」]{0,15})「([^」]+)」",
                    sentence,
                ):
                    action, context, name = match.groups()
                    if "狩獵技能" in context:
                        continue
                    prefix = re.sub(
                        r"^[^\w]+|[，,、\s]+$", "", sentence[: match.start()]
                    )
                    count = re.search(r"(\d+)\s*個", context)
                    add(
                        name,
                        source["id"],
                        count[1] if count else None,
                        context=context,
                        condition=prefix
                        if "追加" in action and prefix.endswith("後")
                        else None,
                    )
    keys = list(dict.fromkeys(digest(url, 24) for url in item.get("images", [])))
    if item["template"] == "agent-v1":
        keys += [
            k
            for k, r in images.items()
            if r.get("verifiedText", {}).get(item["id"], {}).get("snapshot")
            == item["discoverySnapshot"]
            and k not in keys
        ]
    for key in keys:
        record = images.get(key, {})
        note = record.get("verifiedText", {}).get(item["id"], {})
        if (
            not record.get("version")
            or note.get("version") != record["version"]
            or note.get("methodId") != method["id"]
        ):
            continue
        if (
            item["template"] == "agent-v1"
            and note.get("snapshot") != item["discoverySnapshot"]
        ):
            continue
        for line in note["text"].splitlines():
            match = re.fullmatch(r"獎勵[：:]\s*([^｜|]+?)(?:\s*[｜|]\s*(.+))?\s*", line)
            if match:
                add(
                    match[1].strip(),
                    key,
                    condition=match[2].strip() if match[2] else None,
                    verified=True,
                )
    return [
        {**reward, "type": reward_type(reward["name"], reward["category"])}
        for key, reward in result.items()
    ]
