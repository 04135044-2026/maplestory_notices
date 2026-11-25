"""Node-compatible watch identities and current source versions."""

import unicodedata
from urllib.parse import urlsplit

from sqlalchemy import select

from app import models as m
from app.node_backup.html import fingerprint
from app.node_backup.rewards import activity_rewards


def bind_watch(connection, target):
    """Protect known historical watch identities without moving personal rows."""
    path = urlsplit(target["url"])
    from sqlalchemy.dialects.postgresql import insert

    aid, mid = path.path.rsplit("/", 1)[-1], path.fragment or None
    connection.execute(
        insert(m.watch_sources)
        .values(watch_id=target["id"], activity_id=aid, method_id=mid)
        .on_conflict_do_nothing()
    )


def watch_key(activity_id, method_id=None, name=None, group=None):
    return (
        activity_id
        if name is None
        else fingerprint(
            [activity_id, method_id, unicodedata.normalize("NFKC", name), group]
        )
    )


def watch_context(item, images):
    def target(method=None, reward=None):
        ids = (
            set(method["sourceIds"] + method.get("sharedSourceIds", []))
            if method
            else None
        )
        sources = [s for s in item["sources"] if ids is None or s["id"] in ids]
        return {
            "id": watch_key(
                item["id"],
                method["id"] if method else None,
                reward["name"] if reward else None,
                reward.get("group") if reward else None,
            ),
            "kind": "reward" if reward else "activity",
            "label": reward["name"] if reward else item["title"],
            "version": fingerprint([[s.get("text"), s.get("rows")] for s in sources]),
            "url": "/activities/" + item["id"] + ("#" + method["id"] if method else ""),
        }

    return [target()] + [
        target(method, reward)
        for method in item["methods"]
        if method["kind"] == "method"
        for reward in activity_rewards(item, method, images)
    ]


def current_targets(connection):
    current = m.activities.join(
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
    contexts = connection.execute(
        select(m.activity_versions.c.watch_context)
        .select_from(current)
        .order_by(m.activities.c.catalog_order)
    ).scalars()
    result = {}
    for context in contexts:
        if context is None:
            raise ValueError("Replay the Node backup to restore watch context")
        result.update((entry["id"], entry) for entry in context)
    return result


def saved_watches(connection):
    return {r["id"]: dict(r) for r in connection.execute(select(m.watches)).mappings()}


def watch_view(target, saved):
    record = saved.get(target["id"])
    return {
        **target,
        "saved": bool(record),
        "changed": bool(record and record["seen_version"] != target["version"]),
    }
