"""Find missing EventAD notices using saved navigation and current states only."""

from urllib.parse import urljoin

from bs4 import BeautifulSoup
from sqlalchemy import select

from app import models as m
from app.official_http import announcement_url
from app.search import search_catalog

ACTIVE_STATES = {"進行中", "尚未開始", "仍可領獎", "尚未開領"}
EVENTAD_PREFIX = "https://beanfun-event.beanfun.com/EventAD_Mobile/EventAD?eventAdId="


def eventad_url(value, base=None):
    try:
        canonical = announcement_url(urljoin(base, value) if base else value)
    except (ValueError, TypeError):
        return None
    return canonical if canonical.startswith(EVENTAD_PREFIX) else None


def navigation_candidates(sources, excluded_urls=()):
    """Preserve navigation order and merge provenance across saved pages."""
    excluded = {url for value in excluded_urls if (url := eventad_url(value))}
    candidates = {}
    for source in sources:
        base = eventad_url(source["url"])
        if not base:
            continue
        soup = BeautifulSoup(source["html"], "html.parser")
        for link in soup.select("div.nav a[href]"):
            url = eventad_url(link["href"], base)
            if not url or url == base or url in excluded:
                continue
            title = (
                link.get_text(" ", strip=True)
                or " ".join(
                    image.get("alt", "").strip() for image in link.select("img[alt]")
                ).strip()
                or url
            )
            candidate = candidates.setdefault(
                url, {"url": url, "title": title, "sources": []}
            )
            if not any(s["id"] == source["id"] for s in candidate["sources"]):
                candidate["sources"].append(
                    {"id": source["id"], "title": source["title"]}
                )
    return list(candidates.values())


def find_hidden_notices(connection, now, *, rows=None):
    """Six SELECTs with live activities, independent of candidate/source count."""
    if rows is None:
        rows = search_catalog(
            connection, now=now, for_display=True, include_watches=False
        )
    active = [row["activity_id"] for row in rows if row["state"] in ACTIVE_STATES]
    sources = (
        connection.execute(
            select(
                m.notices.c.id,
                m.notices.c.url,
                m.notices.c.title,
                m.source_snapshots.c.html,
            )
            .join(m.source_snapshots, m.source_snapshots.c.notice_id == m.notices.c.id)
            .where(
                m.source_snapshots.c.id.in_(
                    select(m.activities.c.snapshot_id).where(
                        m.activities.c.id.in_(active)
                    )
                )
            )
            .order_by(m.notices.c.id, m.source_snapshots.c.id)
        )
        .mappings()
        .all()
    )
    known = connection.execute(
        select(
            m.notices.c.url,
            select(m.source_snapshots.c.id)
            .where(m.source_snapshots.c.notice_id == m.notices.c.id)
            .exists()
            .label("saved"),
            select(m.notice_jobs.c.notice_id)
            .where(m.notice_jobs.c.notice_id == m.notices.c.id)
            .exists()
            .label("queued"),
        )
    ).mappings()
    return navigation_candidates(
        sources, [r["url"] for r in known if r["saved"] or r["queued"]]
    )
