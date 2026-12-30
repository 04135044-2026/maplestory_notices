"""Official table rows and dated offers for the infographic only."""

import json
import re
from datetime import date

from app.activity_titles import activity_title
from app.periods import TAIPEI
from app.reward_tables import UnsupportedTable, _grid

REWARD = re.compile("獎勵|道具名稱|物品名稱|優惠")
QUANTITY = re.compile("數量|個數")


def table_rewards(method):
    seen = set()
    sources = method.get("own_sources") or method.get("rule_sources", [])
    passes = set()
    for item in sources:
        text = item.get("text", "")
        if re.search("購買.*(?:追加|額外)獎勵", text):
            passes.update(re.findall(r"[【「]([^」】]+通行證)[】」]", text))
    for source in sources:
        if source.get("kind") != "table" or source["source_id"] in seen:
            continue
        seen.add(source["source_id"])
        cells = source.get("structure", {}).get("cells")
        if (
            not cells
            or len(cells) < 2
            or not any(REWARD.search(c["text"]) for c in cells[0] + cells[1])
        ):
            continue
        try:
            grid, _ = _grid(cells)
        except UnsupportedTable:
            continue
        headers = grid[0]
        if "最大合計" in headers and any("核心Lv" in h for h in headers):
            continue
        start = 1
        if any(c.get("rowspan", 1) > 1 for c in cells[0]) and any(
            REWARD.search(c) for c in grid[1]
        ):
            start = 2
        labels = grid[start - 1]
        columns = [
            i
            for i, label in enumerate(labels)
            if REWARD.search(label) and not QUANTITY.search(label)
        ]
        if not columns:
            continue
        # Some tables award a fixed currency as well as a named bonus item.
        currency = [i for i, h in enumerate(headers) if "硬幣" in h or "代幣" in h]
        first = min(columns + currency)
        for index, row in enumerate(grid[start:], start + 1):
            # A long table can repeat its full header between reward tiers.
            if start == 2 and index < len(grid) and grid[index] == labels:
                headers = row
                continue
            if row == labels:
                continue
            condition = "、".join(filter(None, row[:first]))
            paid = ""
            for label, value in zip(labels, row, strict=True):
                if "備註" in label and (
                    match := re.search(r"需啟用\s*([^，；。]+?通行證)", value)
                ):
                    paid = match[1]
            for col in sorted(columns + currency):
                if row[col] in {"", "-", "－", "—", "無"}:
                    continue
                name, quantity = row[col], ""
                if col in currency:
                    name, quantity = headers[col], row[col]
                elif col + 1 < len(row) and QUANTITY.search(labels[col + 1]):
                    quantity = row[col + 1]
                elif match := re.fullmatch(r"(.+?)\s+([0-9]+)個", name):
                    name, quantity = match.groups()
                group = headers[col]
                tier = next(
                    (
                        p
                        for p in sorted(passes)
                        if group.startswith(p.removesuffix("通行證"))
                    ),
                    paid,
                )
                yield {
                    "paid": tier,
                    "recipient": group.removesuffix("獎勵")
                    if len(columns) > 1 and col not in currency
                    else "",
                    "source": source["source_id"],
                    "row": index,
                    "column": col + 1,
                    "header": "、".join(headers[:first]),
                    "condition": condition,
                    "name": name,
                    "quantity": quantity,
                    "group_name": headers[col],
                }


def condition_text(row, formats):
    value = row["condition"] or ""
    if value.isdecimal() and row.get("header"):
        prefix, suffix = formats.get(row["table"], (row["header"] + " ", ""))
        return f"{prefix}{value}{suffix}"
    if re.match(r"^\d+[（(]", value) and row.get("header"):
        return f"{row['header']} {value}"
    return value


def reward_rows(note):
    result = []
    for method in note["methods"]:
        manual = [f for f in method["facts"] if f["label"] == "獎勵" and f["manual"]]
        if manual:
            rows = [
                {"name": line.strip()}
                for f in manual
                for line in f["text"].splitlines()
                if line.strip()
            ]
        else:
            rows = list(table_rewards(method)) or [
                r for r in note["rewards"] if r["method_id"] == method["id"]
            ]
        for index, row in enumerate(rows):
            group = row.get("group_name") or ""
            raw = row.get("condition") or ""
            quantity = row.get("quantity")
            table = json.dumps([method["title"], row.get("source")], ensure_ascii=False)
            key = json.dumps(
                [
                    table,
                    row.get("row", index),
                    row.get("column"),
                    raw,
                    row["name"],
                    quantity,
                    group,
                ],
                ensure_ascii=False,
                separators=(",", ":"),
            )
            result.append(
                {
                    "key": key,
                    "method": activity_title(method["title"]),
                    "table": table,
                    "source": row.get("source"),
                    "row": row.get("row"),
                    "column": row.get("column"),
                    "header": row.get("header", ""),
                    "condition": raw,
                    "name": row["name"],
                    "quantity": quantity,
                    "group": group,
                    "paid": row.get("paid", ""),
                    "recipient": row.get("recipient", ""),
                }
            )
    return result


def daily_offers(note, now):
    days = []
    for view in note["display"]["methods"].values():
        dated = view.get("dated")
        if not dated:
            continue
        for group in dated["groups"]:
            offers = [s["text"].strip() for s in group["sources"] if s["text"].strip()]
            if offers:
                days.append(
                    {"date": date.fromisoformat(group["date"]), "offers": offers}
                )
    if not days:
        return [], []
    days.sort(key=lambda d: d["date"])
    today = now.astimezone(TAIPEI).date()
    upcoming = next((d for d in days if d["date"] >= today), None)
    common = [
        offer
        for offer in dict.fromkeys(days[0]["offers"])
        if len(days) > 1 and all(offer in d["offers"] for d in days)
    ]
    for day in days:
        day["offers"] = [v for v in day["offers"] if v not in common]
        day["state"] = (
            "past" if day["date"] < today else "next" if day is upcoming else "future"
        )
    return days, common


def period_label(periods):
    if not periods:
        return ""
    text = periods[0]["text"]
    if text.startswith("常駐活動"):
        return "常駐活動"
    if periods[0]["label"] == "領獎":
        return "領獎 " + text if "/" in text else ""
    dates = re.findall(r"(?:(\d{4})/)?(\d{1,2})/(\d{1,2})", text)
    if not dates:
        return text
    if len(dates) > 2:
        labels = [f"{int(m)}/{int(d)}" for _, m, d in dates]
        return "、".join(
            dict.fromkeys(
                " 到 ".join(labels[i : i + 2]) for i in range(0, len(labels), 2)
            )
        )
    year, month, day = dates[0]
    if not year:
        return " 到 ".join(f"{int(m)}/{int(d)}" for _, m, d in dates)
    try:
        start = date(int(year), int(month), int(day))
        if len(dates) == 1:
            return f"{start.month}/{start.day}"
        end_year, m, d = dates[1]
        end = date(int(end_year or year), int(m), int(d))
        if end < start and not end_year:
            end = end.replace(year=end.year + 1)
    except ValueError:
        return text
    if end < start:
        return text
    count = (end - start).days + 1
    return f"{start.month}/{start.day} 到 {end.month}/{end.day}　共 {count} 天"


def level_text(qualifications):
    clauses = re.split(r"[；。\n]", "；".join(qualifications))
    eligibility = " ".join(
        c
        for c in clauses
        if not re.search(r"無法參加|不得參加|伺服器轉移|創建「[^」]+」", c)
    )
    eligibility = re.sub(r"技能[^，；。]*", "", eligibility)
    eligibility = re.sub(r"(\d+)\s*級以上角色", r"Lv\1以上角色", eligibility)
    levels = re.findall(
        r"(?:Lv\.?|(?<!裝備)等級[：:]?)\s*(\d+(?:[~～]\d+)?)", eligibility, re.I
    )
    return "／".join(dict.fromkeys("Lv" + level for level in levels))
