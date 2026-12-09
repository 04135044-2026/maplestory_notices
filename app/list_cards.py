"""Group already paginated rows for shared list cards without querying data."""

from itertools import groupby

from app.periods import TAIPEI


def question_days(rows):
    def day(row):
        return row["asked_at"].astimezone(TAIPEI).date()

    return [
        {
            "title": f"{date:%Y/%m/%d}（{'一二三四五六日'[date.weekday()]}）",
            "rows": list(items),
        }
        for date, items in groupby(rows, key=day)
    ]


def notice_groups(rows):
    groups = []
    for kind, title in (
        ("version", "版本公告"),
        ("related", "相關異動"),
        ("routine", "例行維護"),
    ):
        items = [row for row in rows if row["kind"] == kind]
        if items:
            dates = [row["published_date"] for row in items if row["published_date"]]
            groups.append(
                {
                    "kind": kind,
                    "title": title,
                    "rows": items,
                    "latest": max(dates) if dates else None,
                }
            )
    return groups
