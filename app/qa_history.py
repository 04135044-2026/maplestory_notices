"""Database-filtered question history and canonical local navigation URLs."""

import re
from datetime import datetime, time
from urllib.parse import parse_qsl, urlencode, urlsplit
from zoneinfo import ZoneInfo

import sqlalchemy as sa

from app import models as m
from app.search_terms import JS_WHITESPACE, SEARCH_REPLACEMENTS, normalize_search

PAGE_SIZE = 20
STATUSES = {"answered": "已找到答案", "refused": "找不到答案", "failed": "失敗"}
TAIPEI = ZoneInfo("Asia/Taipei")


def filters(params):
    """Ignore invalid individual parameters; reversed dates disable both bounds."""
    clean = {}
    if value := params.get("q", ""):
        clean["q"] = value
    for key in ("from", "to"):
        value = params.get(key, "")
        if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
            try:
                datetime.strptime(value, "%Y-%m-%d")
                clean[key] = value
            except ValueError:
                pass
    date_error = clean.get("from", "") > clean.get("to", "9999-12-31")
    if params.get("status") in STATUSES:
        clean["status"] = params["status"]
    value = params.get("page", "1")
    try:
        page = int(value) if re.fullmatch(r"[0-9]+", value) else 1
    except ValueError:
        page = 1
    return clean, max(1, page), date_error


def history_url(values, page=1):
    params = {**values, "page": page}
    return "/qa?" + urlencode(params)


def return_url(value):
    """Only allow the question history, canonicalizing untrusted form values."""
    if any(ord(c) < 32 or ord(c) == 127 for c in value):
        return "/qa"
    try:
        parsed = urlsplit(value)
    except ValueError:
        return "/qa"
    if parsed.scheme or parsed.netloc or parsed.path != "/qa" or parsed.fragment:
        return "/qa"
    clean, page, _ = filters(dict(parse_qsl(parsed.query)))
    return history_url(clean, page) if parsed.query else "/qa"


def history(connection, params):
    clean, page, date_error = filters(params)
    conditions = []
    if needle := normalize_search(clean.get("q", "")):
        normalized = sa.func.lower(
            sa.func.normalize(m.qa_questions.c.question, sa.text("NFKC"))
        )
        for original, replacement in SEARCH_REPLACEMENTS:
            normalized = sa.func.replace(normalized, original, replacement)
        normalized = sa.func.translate(normalized, JS_WHITESPACE, "")
        conditions.append(normalized.contains(needle, autoescape=True))
    if not date_error:
        for key, end in (("from", False), ("to", True)):
            if key in clean:
                day = datetime.strptime(clean[key], "%Y-%m-%d").date()
                bound = datetime.combine(day, time.max if end else time.min, TAIPEI)
                conditions.append(
                    m.qa_questions.c.asked_at <= bound
                    if end
                    else m.qa_questions.c.asked_at >= bound
                )
    status = clean.get("status")
    if status == "failed":
        conditions.append(m.qa_questions.c.status == "failed")
    elif status:
        conditions.extend(
            [
                m.qa_questions.c.status == "done",
                m.qa_questions.c.refused.is_(status == "refused"),
            ]
        )
    total = connection.scalar(
        sa.select(sa.func.count()).select_from(m.qa_questions).where(*conditions)
    )
    pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    page = min(page, pages)
    rows = (
        connection.execute(
            sa.select(m.qa_questions, m.activities.c.title.label("activity_title"))
            .outerjoin(m.activities, m.qa_questions.c.activity_id == m.activities.c.id)
            .where(*conditions)
            .order_by(m.qa_questions.c.asked_at.desc(), m.qa_questions.c.id)
            .limit(PAGE_SIZE)
            .offset((page - 1) * PAGE_SIZE)
        )
        .mappings()
        .all()
    )
    return {
        "rows": rows,
        "total": total,
        "page": page,
        "pages": pages,
        "filters": clean,
        "statuses": STATUSES,
        "date_error": "起始日期晚於結束日期，未套用日期篩選。" if date_error else None,
        "empty_message": "沒有符合條件的提問" if not rows else None,
        "url": history_url(clean, page),
        "previous_url": history_url(clean, page - 1) if page > 1 else None,
        "next_url": history_url(clean, page + 1) if page < pages else None,
    }
