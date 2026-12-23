"""Home presentation using existing search states and calendar events."""

from datetime import timedelta

from app.periods import TAIPEI
from app.search_terms import trim_query


def date_label(row):
    from app.overview import activity_deadline

    state = row["state"]
    if state == "尚未開始":
        point = row.get("participation", {}).get("start") or {}
        return (
            point["date"][5:].replace("-", "/") + " 開始"
            if point.get("date")
            else "時間待確認"
        )
    point = activity_deadline(row)
    if point:
        return point["date"][5:].replace("-", "/") + (
            " 已結束" if state == "已結束" else ""
        )
    return "常駐" if row.get("participation", {}).get("permanent") else "時間待確認"


def default_status(params, query):
    return params.get("status", "" if trim_query(query) else "進行中")


def week_days(load, now):
    today = now.astimezone(TAIPEI).date()
    monday = today - timedelta(days=today.weekday())
    months = {}
    days = []
    for n in range(7):
        day = monday + timedelta(days=n)
        month = day.strftime("%Y-%m")
        if month not in months:
            months[month] = load(month)
        days.append(
            {
                "date": day.isoformat(),
                "number": day.day,
                "weekday": "一二三四五六日"[n],
                "today": day == today,
                "events": months[month]["days"].get(day.isoformat(), []),
            }
        )
    return days


def notice_cards(overview, now):
    """Keep every child, combine single announcements, sort by cutoff."""
    from app.overview import activity_deadline

    cards, singles = [], []
    for group in overview["groups"]:
        children = group["children"] + group["ended_children"]
        for row in children:
            row["date_label"] = date_label(row)

            def normalize(text):
                return "".join(text.replace("【", "").replace("】", "").split())

            row["show_source"] = normalize(row["source_title"]) != normalize(
                row["activity_title"]
            )
            cutoff = activity_deadline(row)
            row["remaining_days"] = None
            if row["expiring_soon"] and cutoff:
                from datetime import date

                row["remaining_days"] = (
                    date.fromisoformat(cutoff["date"]) - now.astimezone(TAIPEI).date()
                ).days
        if len({r["activity_id"] for r in children}) == 1:
            methods = sorted(children, key=lambda row: row["deadline_text"] or "9999")
            if len(methods) > 1:
                parent = dict(methods[0])
                parent["activity_title"] = group["activity_title"]
                parent["show_source"] = normalize(parent["source_title"]) != normalize(
                    parent["activity_title"]
                )
                parent["url"] = parent["url"].split("#", 1)[0]
                parent["methods"] = methods
                singles.append(parent)
            else:
                singles.extend(children)
        else:
            cards.append({"title": group["title"], "children": children})
    if singles:
        cards.append({"title": "其他活動", "children": singles})

    def cutoff(row):
        return row["deadline_text"] or "9999"

    for card in cards:
        card["children"].sort(key=cutoff)
    cards.sort(
        key=lambda c: (
            c["title"] == "其他活動",
            cutoff(c["children"][0]) if c["children"] else "9999",
        )
    )
    return cards
