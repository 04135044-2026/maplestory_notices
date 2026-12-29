"""Read-only name search over the currently selected database versions."""

from collections import defaultdict

from sqlalchemy import select

from app import models as m
from app.notice_periods import announcement_period, with_announcement
from app.overview import STATE_PRIORITY
from app.periods import (
    activity_state,
    database_timelines,
    expiring_soon,
    period_text,
    reward_availability,
)
from app.search_terms import (
    REWARD_TYPES,
    STATUSES,
    contains_terms,
    literal_contains,
    reward_matches,
    trim_query,
)
from app.search_terms import (
    reward_type as classify_reward,
)
from app.term_store import load_terms
from app.watch import current_targets, saved_watches, watch_key, watch_view


def current_catalog():
    return (
        m.activities.join(
            m.activity_versions,
            (m.activities.c.id == m.activity_versions.c.activity_id)
            & (m.activities.c.snapshot_id == m.activity_versions.c.snapshot_id)
            & (
                m.activities.c.source_fingerprint
                == m.activity_versions.c.source_fingerprint
            )
            & (
                m.activities.c.result_fingerprint
                == m.activity_versions.c.result_fingerprint
            ),
        )
        .join(m.notices, m.activities.c.notice_id == m.notices.c.id)
        .join(m.source_snapshots, m.activities.c.snapshot_id == m.source_snapshots.c.id)
        .outerjoin(
            m.notice_registry, m.activities.c.notice_id == m.notice_registry.c.notice_id
        )
    )


def dashboard_activities(connection, now):
    """Project only activity states, without loading rewards, methods or watches."""
    periods = database_timelines(connection, require_search=True)
    rows = (
        connection.execute(
            select(
                m.activities.c.id,
                m.activities.c.snapshot_id,
                m.notice_registry.c.published_date,
            )
            .select_from(current_catalog())
            .where(m.activity_versions.c.payload["method_ids"] != [])
            .order_by(m.activities.c.catalog_order, m.activities.c.id)
        )
        .mappings()
        .all()
    )
    states = {
        row["id"]: activity_state(periods[(row["id"], None)], now) for row in rows
    }
    # Only an uncertain state can be changed by the whole announcement.
    needed = {r["snapshot_id"] for r in rows if states[r["id"]] == "時間待確認"}
    if needed:
        snapshots = m.source_snapshots
        html = dict(
            connection.execute(
                select(snapshots.c.id, snapshots.c.html).where(
                    snapshots.c.id.in_(needed)
                )
            ).all()
        )
        announcements = {}
        for row in rows:
            aid, sid = row["id"], row["snapshot_id"]
            if states[aid] != "時間待確認":
                continue
            if sid not in announcements:
                announcements[sid] = announcement_period(
                    bytes(html[sid]).decode("utf-8"), row["published_date"]
                )
            dates = with_announcement(periods[(aid, None)], announcements[sid])
            states[aid] = activity_state(dates, now)
    return [dict(activity_id=aid, state=state) for aid, state in states.items()]


def search_catalog(
    connection,
    query="",
    status="",
    reward_type="",
    *,
    now,
    for_display=False,
    watched=False,
    include_watches=True,
    supplement_notice=True,
    terms=None,
    retrieval_aliases=False,
    status_counts=None,
):
    """Return matching activities, methods and verified rewards; execute SELECTs only.

    The caller owns the connection/transaction. No corrections are refreshed and
    no backup files, models, vector stores or network services are consulted.
    for_display adds notice/catalog identity and current method children from
    the already loaded rows;
    the default API payload and search ordering remain unchanged.
    include_watches=False omits personal state and ignores watched filtering,
    allowing read-only pages to reuse display data without watch-table reads.
    """
    if len(query) > 500:
        raise ValueError("搜尋文字最多 500 字")
    if now.tzinfo is None:
        raise ValueError("The search clock must include a timezone")
    query = trim_query(query)
    watched = watched and include_watches
    status = status if status in STATUSES else ""
    reward_type = reward_type if reward_type in REWARD_TYPES else ""
    current = current_catalog()
    activities = list(
        connection.execute(
            select(
                m.activities,
                m.activity_versions.c.id.label("version_id"),
                m.activity_versions.c.payload,
                m.notices.c.title.label("notice_title"),
                m.source_snapshots.c.html.label("notice_html"),
                m.notice_registry.c.published_date,
            )
            .select_from(current)
            .where(m.activity_versions.c.payload["method_ids"] != [])
            .order_by(m.activities.c.catalog_order, m.activities.c.id)
        ).mappings()
    )
    if any(a["catalog_order"] is None for a in activities):
        raise ValueError("Replay the Node backup to restore catalog ordering")
    if not activities:
        return []
    terms = terms if terms is not None else load_terms(connection)
    aliases = terms.matched_aliases(query) if retrieval_aliases else []

    def alias_match(value):
        return any(
            contains_terms(value, r["also_find"], r["exclude_terms"]) for r in aliases
        )

    announcements = {}
    if supplement_notice:
        for activity in activities:
            sid = activity["snapshot_id"]
            if sid not in announcements:
                announcements[sid] = announcement_period(
                    bytes(activity["notice_html"]).decode("utf-8"),
                    activity["published_date"],
                )
    versions = [a["version_id"] for a in activities]
    methods = {
        row["id"]: row for row in connection.execute(select(m.methods)).mappings()
    }
    rewards = defaultdict(list)
    for row in connection.execute(
        select(m.rewards).where(m.rewards.c.activity_version_id.in_(versions))
    ).mappings():
        if row["search_context"] is None:
            raise ValueError("Replay the Node backup to restore reward search context")
        if (
            terms.classes is not None
            and terms.classify(row["name"], row["category"])["not_item"]
        ):
            continue
        # Apply current classification to cached imports without writing them.
        row = {
            **row,
            "search_context": {
                **row["search_context"],
                "type": classify_reward(row["name"], row["category"], terms=terms),
            },
        }
        rewards[(row["activity_version_id"], row["method_id"])].append(row)
    for values in rewards.values():
        values.sort(key=lambda row: row["search_context"]["order"])
    periods = database_timelines(connection, require_search=True)
    current_methods = {
        activity["id"]: [
            methods[mid]
            for mid in dict.fromkeys(activity["payload"]["method_ids"])
            if mid in methods and methods[mid]["activity_id"] == activity["id"]
        ]
        for activity in activities
    }
    saved = (
        saved_watches(connection)
        if include_watches and (watched or for_display)
        else {}
    )
    targets = current_targets(connection) if include_watches and for_display else {}

    from app.image_evidence import live

    image_hits = live(connection) if query and not reward_type else []
    entries = {}

    def entry(activity, method=None, reward=None):
        cache_key = (
            activity["id"],
            method["id"] if method else None,
            reward["id"] if reward else None,
        )
        if cache_key in entries:
            return entries[cache_key]
        mid = method["id"] if method else None
        whole = announcements.get(activity["snapshot_id"])
        dates = with_announcement(periods[(activity["id"], mid)], whole)
        state = activity_state(dates, now)
        participation, claim = dates["participation"], dates["claim"]
        end = participation.get("end")
        condition = reward["condition"] if reward else None
        if (
            reward
            and terms.slot_targets(query)
            and terms.classify(reward["name"], reward["category"])["fine"] == "點裝"
            and terms.cash_slot(reward["name"])["slot"] == "套組"
        ):
            from app.cash_slots import SET_NOTE

            condition = "；".join(filter(None, (condition, SET_NOTE)))
        result = {
            "kind": "reward" if reward else "method" if method else "activity",
            "activity_id": activity["id"],
            "activity_title": activity["title"],
            "method_id": mid,
            "method_title": method["title"] if method else None,
            "method_count": len(current_methods[activity["id"]]),
            "reward": (
                {
                    "id": reward["id"],
                    "name": reward["name"],
                    "quantity": reward["quantity"],
                    "category": reward["category"],
                    "group": reward["group_name"],
                    "condition": condition,
                    "type": reward["search_context"]["type"],
                    "possible": reward["search_context"]["possible"],
                }
                if reward
                else None
            ),
            "state": state,
            "announcement_period": whole,
            "expiring_soon": expiring_soon(dates, state, now),
            "needs_reanalysis": activity["needs_reanalysis"],
            "participation": participation,
            "claim": claim,
            "participation_text": period_text(participation, now=now),
            "claim_text": period_text(claim),
            "end_date": end["date"] if end else None,
            "availability": reward_availability(dates, now),
            "source_title": activity["payload"].get(
                "page_title", activity["notice_title"]
            ),
            "url": "/activities/" + activity["id"] + ("#" + mid if mid else ""),
        }
        if for_display:
            key = watch_key(
                activity["id"],
                mid,
                reward["name"] if reward else None,
                reward["group_name"] if reward else None,
            )
            if include_watches and (method is None or reward):
                result["watch"] = watch_view(targets[key], saved)
            result.update(
                notice_id=activity["notice_id"], catalog_order=activity["catalog_order"]
            )
            if method is None:
                result["overview_methods"] = [
                    {**entry(activity, method), "activity_title": method["title"]}
                    for method in current_methods[activity["id"]]
                ]
        entries[cache_key] = result
        return result

    def collect(status):
        candidates, reward_activities, reward_methods = [], set(), set()
        for activity in activities:
            if status and not query and not reward_type and not watched:
                candidate = entry(activity)
                if candidate["state"] == status:
                    candidates.append(candidate)
                else:
                    candidates.extend(
                        row
                        for method in current_methods[activity["id"]]
                        if (row := entry(activity, method))["state"] == status
                    )
                continue
            activity_matches = (
                literal_contains(activity["title"], query)
                or alias_match(activity["title"])
                or any(
                    r["activity_id"] == activity["id"]
                    and not r["methods"]
                    and literal_contains(r["search_text"], query)
                    for r in image_hits
                )
            )
            if not reward_type and activity_matches:
                candidate = entry(activity)
                if not status or candidate["state"] == status:
                    candidates.append(candidate)
            if not query and not reward_type and not watched:
                continue
            for method in current_methods[activity["id"]]:
                mid = method["id"]
                method_entry = entry(activity, method)
                matches = [
                    r
                    for r in rewards[(activity["version_id"], mid)]
                    if reward_matches(r, query, terms=terms)
                    or any(reward_matches(r, a["term"], terms=terms) for a in aliases)
                ]
                if query and matches:
                    reward_activities.add(activity["id"])
                    reward_methods.add(mid)
                if status and method_entry["state"] != status:
                    continue
                if (
                    not reward_type
                    and query
                    and not activity_matches
                    and (
                        literal_contains(method["title"], query)
                        or alias_match(method["title"])
                        or any(
                            r["activity_id"] == activity["id"]
                            and mid in r["methods"]
                            and literal_contains(r["search_text"], query)
                            for r in image_hits
                        )
                    )
                ):
                    candidates.append(method_entry)
                for reward in matches:
                    if (
                        not reward_type
                        or reward["search_context"]["type"] == reward_type
                    ):
                        candidates.append(entry(activity, method, reward))
        candidates = [
            row
            for row in candidates
            if row["kind"] == "reward"
            or not query
            or (
                row["method_id"] not in reward_methods
                if row["method_id"]
                else row["activity_id"] not in reward_activities
            )
        ]
        if watched:
            candidates = [
                row
                for row in candidates
                if row["kind"] != "method"
                and watch_key(
                    row["activity_id"],
                    row["method_id"],
                    row["reward"]["name"] if row["reward"] else None,
                    row["reward"]["group"] if row["reward"] else None,
                )
                in saved
            ]
        return sorted(
            candidates,
            key=lambda row: (
                STATE_PRIORITY.index(row["state"])
                if watched
                else (
                    2
                    if row["state"] == "已結束"
                    else 1
                    if row["state"] == "時間待確認"
                    else 0
                ),
                int(row["kind"] != "reward") if query else 0,
            ),
        )

    if status_counts is not None:
        status_counts.update({value: len(collect(value)) for value in ("", *STATUSES)})
    return collect(status)
