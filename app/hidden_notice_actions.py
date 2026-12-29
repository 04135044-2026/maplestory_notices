"""Revalidate selected navigation candidates under the existing write lock."""

import sqlalchemy as sa
from fastapi import HTTPException
from sqlalchemy.dialects.postgresql import insert

from app import models as m
from app.hidden_notices import eventad_url, find_hidden_notices
from app.notice_jobs import enqueue, write_lock
from app.notice_rules import effective_rule
from app.periods import TAIPEI


def available(connection):
    schema = (
        connection.get_execution_options()
        .get("schema_translate_map", {})
        .get(None, "public")
    )
    return sa.inspect(connection).has_table("hidden_notice_skips", schema=schema)


def hidden_notice_view(connection, now, *, rows=None):
    if not available(connection):
        return {
            "navigation_candidates": [],
            "navigation_skipped": [],
            "navigation_available": False,
        }
    candidates = find_hidden_notices(connection, now, rows=rows)
    skipped = list(
        connection.execute(
            sa.select(m.hidden_notice_skips)
            .where(m.hidden_notice_skips.c.skipped.is_(True))
            .order_by(m.hidden_notice_skips.c.updated_at, m.hidden_notice_skips.c.url)
        ).mappings()
    )
    excluded = {r["url"] for r in skipped}
    return {
        "navigation_candidates": [c for c in candidates if c["url"] not in excluded],
        "navigation_skipped": skipped,
        "navigation_available": True,
    }


def checked_urls(values):
    urls = []
    for value in values:
        url = eventad_url(value)
        if not url:
            raise HTTPException(422, "請選擇目前列出的官方活動專頁。")
        if url not in urls:
            urls.append(url)
    return urls


def current_candidates(connection, now):
    view = hidden_notice_view(connection, now)
    if not view["navigation_available"]:
        raise HTTPException(503, "公告維護功能尚未啟用，請先完成資料庫升級。")
    return {c["url"]: c for c in view["navigation_candidates"]}


def queue_hidden_notices(connection, values, now):
    urls = checked_urls(values)
    if not urls:
        return 0
    write_lock(connection)
    current = current_candidates(connection, now)
    if not set(urls) <= current.keys():
        raise HTTPException(422, "候選公告已變更，請重新載入公告頁。")
    today = now.astimezone(TAIPEI).date()
    run_id = connection.scalar(
        m.discovery_runs.insert()
        .values(
            checked_at=now,
            start_date=today,
            end_date=today,
            pages=0,
            candidate_count=len(urls),
            selected_count=0,
            saved_count=0,
            changed_count=0,
        )
        .returning(m.discovery_runs.c.id)
    )
    added = enqueue(
        connection,
        [{**current[url], "kind": "version"} for url in urls],
        {},
        run_id,
        now,
    )
    if added != len(urls):
        raise HTTPException(409, "候選公告已排入，請重新載入公告頁。")
    rules = connection.scalars(
        sa.select(effective_rule())
        .select_from(
            m.notices.outerjoin(
                m.notice_rule_versions,
                m.notices.c.id == m.notice_rule_versions.c.notice_id,
            )
        )
        .where(m.notices.c.url.in_(urls))
    ).all()
    if len(rules) != len(urls) or any(rule != "v2" for rule in rules):
        raise HTTPException(409, "候選公告已有其他規則版本，請先核對規則選擇。")
    connection.execute(
        m.discovery_runs.update()
        .where(m.discovery_runs.c.id == run_id)
        .values(selected_count=added)
    )
    return added


def set_navigation_skip(connection, values, skipped, now):
    urls = checked_urls(values)
    if len(urls) != 1 or len(values) != 1:
        raise HTTPException(422, "請選擇一篇公告。")
    url = urls[0]
    write_lock(connection)
    if not skipped:
        if not available(connection):
            raise HTTPException(503, "公告維護功能尚未啟用，請先完成資料庫升級。")
        changed = connection.execute(
            m.hidden_notice_skips.update()
            .where(
                m.hidden_notice_skips.c.url == url,
                m.hidden_notice_skips.c.skipped.is_(True),
            )
            .values(skipped=False, updated_at=now)
        ).rowcount
        if changed != 1:
            raise HTTPException(404, "找不到已略過的公告。")
        return
    current = current_candidates(connection, now)
    if url not in current:
        raise HTTPException(422, "候選公告已變更，請重新載入公告頁。")
    candidate = current[url]
    values = {
        "url": url,
        "title": candidate["title"],
        "sources": candidate["sources"],
        "skipped": True,
        "updated_at": now,
    }
    connection.execute(
        insert(m.hidden_notice_skips)
        .values(**values)
        .on_conflict_do_update(
            index_elements=[m.hidden_notice_skips.c.url],
            set_={k: v for k, v in values.items() if k != "url"},
        )
    )
