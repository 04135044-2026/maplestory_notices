"""Pure presentation helpers for the activity overview and search cards."""

from datetime import date, datetime

from app.periods import TAIPEI
from app.search_terms import REWARD_TYPES, STATUSES, trim_query

STATE_PRIORITY = ("進行中", "仍可領獎", "尚未開領", "尚未開始", "時間待確認", "已結束")


def should_group(query="", reward_type=""):
    return not trim_query(query) and reward_type not in REWARD_TYPES


def group_state(rows):
    return min((row["state"] for row in rows), key=STATE_PRIORITY.index)


def deadline_key(point):
    return (
        point["date"],
        point.get("exact") if point.get("exact") is not None else float("inf"),
    )


def deadline_text(point):
    if not point:
        return ""
    label = point["date"].replace("-", "/")
    if point.get("exact") is not None:
        label += datetime.fromtimestamp(point["exact"] / 1000, TAIPEI).strftime(
            " %H:%M"
        )
    return label


def activity_deadline(row):
    """Choose the displayed cutoff without changing search end_date or state."""

    def endpoint(kind):
        point = row.get(kind, {}).get("end")
        if not point or not point.get("date"):
            return None
        return {
            **point,
            "label": "結束於"
            if row["state"] == "已結束"
            else "領獎至"
            if kind == "claim"
            else "截止日",
        }

    state = row["state"]
    if state in ("進行中", "尚未開始"):
        return endpoint("participation")
    if state in ("仍可領獎", "尚未開領"):
        return endpoint("claim")
    if state == "已結束":
        points = [p for p in (endpoint("participation"), endpoint("claim")) if p]
        if not points and row.get("announcement_period"):
            point = row["announcement_period"]["end"]
            return {**point, "label": "結束於"}
        return max(points, key=deadline_key) if points else None
    return None


def present_overview(rows, query="", reward_type="", *, status="", now=None):
    if not should_group(query, reward_type) or any(
        r["kind"] != "activity" for r in rows
    ):
        return None
    return group_activities(rows, status=status, now=now)


def group_activities(rows, deadline_for=activity_deadline, *, status="", now=None):
    """Aggregate displayed activity or method children without changing filters."""
    notices = {}
    for row in rows:
        notices.setdefault(row["notice_id"], []).append(row)
    groups = []
    older_ended = False
    if now is not None and now.tzinfo is None:
        raise ValueError("The overview clock must include a timezone")
    limit_ended = now is not None and status not in STATUSES

    def recent(row):
        point = deadline_for(row)
        if not point:
            return False
        day = (
            datetime.fromtimestamp(point["exact"] / 1000, TAIPEI).date()
            if point.get("exact") is not None
            else date.fromisoformat(point["date"])
        )
        return 0 <= (now.astimezone(TAIPEI).date() - day).days <= 30

    for notice_id, values in notices.items():
        children = sorted(values, key=lambda r: (r["catalog_order"], r["activity_id"]))
        expand_methods = (
            len(children) == 1 and len(children[0].get("overview_methods", [])) > 1
        )
        display_children = (
            children[0]["overview_methods"] if expand_methods else children
        )
        if limit_ended and group_state(display_children) == "已結束":
            remaining = [row for row in display_children if recent(row)]
            older_ended |= len(remaining) != len(display_children)
            display_children = remaining
            if not display_children:
                continue
        first = children[0] if expand_methods else display_children[0]
        state = group_state(display_children)
        expiring = any(r["expiring_soon"] for r in display_children)
        ended = state == "已結束"
        candidates = [
            deadline_for(r) for r in display_children if ended or r["state"] != "已結束"
        ]
        candidates = [point for point in candidates if point]
        deadline = (
            (max if ended else min)(candidates, key=deadline_key)
            if candidates
            else None
        )

        def child_row(row, state=state, expiring=expiring):
            cutoff = deadline_for(row)
            return {
                **row,
                "item_id": row.get("method_id") or row["activity_id"],
                "deadline_text": deadline_text(cutoff),
                "deadline_label": (cutoff or {}).get("label", "截止日"),
                "show_state": row["state"] != state or row["expiring_soon"] != expiring,
            }

        hidden_ended = (
            [r for r in display_children if r["state"] == "已結束"]
            if not status and not ended
            else []
        )
        visible = [r for r in display_children if r not in hidden_ended]
        groups.append(
            {
                "notice_id": notice_id,
                "title": children[0]["source_title"],
                "state": state,
                "expiring_soon": expiring,
                "deadline": deadline,
                "deadline_text": deadline_text(deadline),
                "deadline_label": deadline.get("label", "截止日") if deadline else "",
                "catalog_order": first["catalog_order"],
                "single": len(children) == 1 and not expand_methods,
                "method_group": expand_methods,
                "activity_title": children[0]["activity_title"],
                "activity_count": 1 if expand_methods else len(visible),
                "visible_count": len(visible),
                "ended_children": [child_row(row) for row in hidden_ended],
                "first_activity_id": first["activity_id"],
                "children": [child_row(row) for row in visible],
            }
        )

    def order(group):
        point = group["deadline"]
        # ISO days sort chronologically; ended dates sort in reverse calendar order.
        day = datetime.fromisoformat(point["date"]).toordinal() if point else 0
        exact = point.get("exact") if point else None
        reverse = -1 if group["state"] == "已結束" else 1
        return (
            0
            if group["state"] in {"進行中", "仍可領獎"}
            else STATE_PRIORITY.index(group["state"]),
            point is None,
            day * reverse,
            exact * reverse if exact is not None else float("inf"),
            group["catalog_order"],
            group["first_activity_id"],
        )

    groups.sort(key=order)
    ended_groups = [g for g in groups if g["state"] == "已結束"]
    collapse = status != "已結束"
    return {
        "groups": groups,
        "current": [g for g in groups if not collapse or g["state"] != "已結束"],
        "ended": ended_groups if collapse else [],
        "ended_count": sum(g["activity_count"] for g in ended_groups),
        "older_ended": older_ended,
    }


def reward_context(row):
    """Join only meaningful context, avoiding separators for missing categories."""
    reward = row["reward"]
    title = row["activity_title"].strip()
    if row["method_count"] > 1 and (row.get("method_title") or "").strip():
        title = " › ".join(p for p in (title, row["method_title"].strip()) if p)
    category = next(
        (
            value.strip()
            for value in (reward.get("category"), reward.get("type"))
            if value and value.strip()
        ),
        "",
    )
    return " · ".join(
        part
        for part in (
            title,
            category,
            (reward.get("group") or "").strip(),
            "可能獎勵" if reward.get("possible") else "",
        )
        if part
    )
