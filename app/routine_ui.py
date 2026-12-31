"""Activity time comparisons, maintainer form and dashboard links."""

import hashlib
import json
import re
from datetime import datetime
from itertools import zip_longest

import sqlalchemy as sa

from app import models as m
from app import routine_store as store
from app.periods import TAIPEI, compare
from app.routine_times import points
from app.search import current_catalog


def revision(view):
    return hashlib.sha256(json.dumps(view, sort_keys=True).encode()).hexdigest()


def day(value):
    return value.replace("-", "/")


def clock(point):
    if point["exact"] is None:
        return ""
    return datetime.fromtimestamp(point["exact"] / 1000, TAIPEI).strftime("%H:%M")


def describe(point):
    return day(point["date"]) + " " + (clock(point) or "時刻未載明")


def changes(view):
    for key, label in (("page", "活動頁"), ("routine", "開機公告")):
        before = view["choice"]["baseline"].get(key) or []
        after = view["evidence"].get(key) or []
        if not before or key == "routine" and not after:
            continue
        for i, (old, new) in enumerate(zip_longest(before, after), 1):
            prefix = label if len(before) == len(after) == 1 else f"{label}第{i}波"
            if not old or not new:
                part = old or new
                yield (
                    prefix
                    + ("已移除" if old else "新增")
                    + day(part["start"]["date"])
                    + " ～ "
                    + day(part["end"]["date"])
                )
                continue
            for side, name in (("start", "開始"), ("end", "截止")):
                a, b = old[side], new[side]
                if a["date"] != b["date"] or (
                    a["exact"] is not None
                    and b["exact"] is not None
                    and a["exact"] != b["exact"]
                ):
                    yield f"{prefix}{name}從{describe(a)}改成{describe(b)}"


def panel(connection, aid, period):
    from app.recurrence_store import anchor_table_name, request_anchors

    # The timeline read has already checked schema support and loaded every match.
    cache = request_anchors.get()
    key = (connection, anchor_table_name(connection))
    if cache is not None and key in cache:
        _, matches = cache[key]
        if aid not in matches:
            return None
    elif not store.available(connection):
        return None
    view = store.state(connection, aid)
    if not view:
        return None
    evidence, choice = view["evidence"], view["choice"]
    if evidence["status"] == "absent" and not choice:
        return None
    if choice:
        current = choice["selected"]
    else:
        current = [points(part) for part in period.get("phases") or [period]]
    notice = (choice or {}).get("origin", evidence).get("notice")
    return dict(
        **view,
        revision=revision(view),
        notice=notice,
        different=evidence["status"] == "different",
        filled=not choice and period.get("confirmed_time") == "routine",
        changes=list(changes(view)) if view["review"] else [],
        parts=current,
        clock=clock,
        day=day,
    )


class FieldError(ValueError):
    def __init__(self, number, field, reason, count):
        self.field = f"{number}-{field}"
        prefix = f"第{number}波" if count > 1 else ""
        super().__init__(prefix + reason)


def manual_parts(form, count):
    parts = []
    for i in range(1, count + 1):
        maintenance = f"{i}-maintenance" in form
        part = {"after_maintenance": maintenance}
        for side, label in (("start", "開始"), ("end", "截止")):
            value = form.get(f"{i}-{side}", [""])[0].strip()
            if not value:
                raise FieldError(i, side, f"請填寫{label}日期", count)
            try:
                match = re.fullmatch(
                    r"(\d{4})([/-])(\d{1,2})\2(\d{1,2})", value, re.ASCII
                )
                if not match:
                    raise ValueError
                date = datetime(int(match[1]), int(match[3]), int(match[4]))
            except ValueError:
                raise FieldError(
                    i, side, f"{label}日期格式不正確，例如 2027/01/26", count
                ) from None
            exact = None
            time = form.get(f"{i}-{side}-time", [""])[0].strip()
            if time and not (side == "start" and maintenance):
                try:
                    match = re.fullmatch(r"(\d{1,2})[:：](\d{1,2})", time, re.ASCII)
                    if not match:
                        raise ValueError
                    moment = date.replace(
                        hour=int(match[1]), minute=int(match[2]), tzinfo=TAIPEI
                    )
                    exact = int(moment.timestamp() * 1000)
                except (ValueError, OSError, OverflowError):
                    raise FieldError(
                        i, side + "-time", f"{label}時刻格式不正確，例如 23:59", count
                    ) from None
            part[side] = {"date": date.date().isoformat(), "exact": exact}
        try:
            store.validate([part])
        except ValueError:
            same_day = part["end"]["date"] == part["start"]["date"]
            raise FieldError(
                i, "end-time" if same_day else "end", "截止早於開始", count
            ) from None
        if parts:
            try:
                store.validate([parts[-1], part])
            except ValueError:
                same_day = parts[-1]["end"]["date"] == part["start"]["date"]
                target = "start-time" if same_day and not maintenance else "start"
                raise FieldError(i, target, "和前一波重疊", count) from None
        parts.append(part)
    return parts


def submit(connection, aid, form):
    if not store.available(connection):
        return False
    view = store.state(connection, aid)
    if not view or form.get("revision") != [revision(view)]:
        return False
    source = form.get("source", [""])[0]
    manual = None
    if source == "manual":
        manual = manual_parts(form, len(view["evidence"]["page"]))
    try:
        store.save(connection, aid, view, source, manual=manual)
    except ValueError:
        if store.state(connection, aid) != view:
            return False
        raise
    connection.commit()
    return True


def pending(connection, now):
    if not store.available(connection):
        return [], []
    matches = m.routine_matches
    query = (
        sa.select(m.activities.c.id, m.activities.c.title, matches.c.evidence)
        .select_from(
            current_catalog().join(matches, matches.c.activity_id == m.activities.c.id)
        )
        .where(m.activity_versions.c.payload["method_ids"] != [])
        .order_by(m.activities.c.catalog_order, m.activities.c.id)
    )
    latest = store.latest(connection)
    conflicts, reviews = [], []
    for aid, title, evidence in connection.execute(query):
        row = latest.get(aid)
        choice = row.decision if row and row.decision["source"] != "auto" else None
        if choice and store.needs_review(evidence, choice):
            group = reviews
        elif not choice and evidence["status"] == "different":
            group = conflicts
        else:
            continue
        if all(
            evidence.get(key)
            and all(
                compare(part["end"], now, date_only_today=-1) == 1
                for part in evidence[key]
            )
            for key in ("page", "routine")
        ):
            continue
        group.append({"title": title, "href": f"/activities/{aid}#routine-time"})
    return conflicts, reviews
