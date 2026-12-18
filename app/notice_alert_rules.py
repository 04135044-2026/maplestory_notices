"""One-page official alert discovery and literal, non-AI time extraction."""

import logging
import re
import unicodedata
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from app.discovery import published_date
from app.error_redaction import redact_error_message
from app.official_http import (
    ORIGIN,
    OfficialFormatError,
    announcement_url,
    official_session,
)

ALERT_TERMS = (
    "臨時維護",
    "延長維護",
    "維護延長",
    "改版維護",
    "緊急維護",
    "已知問題",
    "錯誤修正",
    "問題修正",
    "異常",
    "補償",
)
TIME_LIMIT = 3
logger = logging.getLogger(__name__)
DATE = (
    r"(?:(?:[0-9]{4}[/年.-])?[0-9]{1,2}[/月.-][0-9]{1,2}日?(?:\s*\([^()\n]{1,9}\))?\s*)"
)
CLOCK = r"(?:[01]?[0-9]|2[0-3]):[0-5][0-9]"
TIME_RANGE = re.compile(
    rf"(?<![0-9:])(?:{DATE})?{CLOCK}\s*(?:[~〜–—-]\s*(?:延長(?:至|到)?)?|至|到|延長至)\s*(?:{DATE})?{CLOCK}(?![0-9])"
)


def should_alert(title):
    title = unicodedata.normalize("NFKC", title)
    if "例行維護" in title:
        return "延長" in title
    return any(term in title for term in ALERT_TERMS)


def extract_times(html):
    text = BeautifulSoup(html, "html5lib").get_text(" ", strip=True)
    text = unicodedata.normalize("NFKC", text)
    found = []
    for match in TIME_RANGE.finditer(text):
        value = re.sub(r"\s+", " ", match.group().strip())
        value = re.sub(r"\s*[~〜]\s*", "～", value)
        if value not in found:
            found.append(value)
        if len(found) == TIME_LIMIT:
            break
    return found


def first_page(http, *, secrets=()):
    post = official_session(http, "/main")
    dataset = post(
        "/main?handler=BulletinProxy",
        {
            "Kind": "0",
            "Page": "1",
            "method": "0",
            "PageSize": "10",
        },
    )
    rows = dataset.get("table")
    if not isinstance(rows, list):
        raise OfficialFormatError("官網公告列表格式已變更。")
    result = {}
    for row in rows:
        if (
            not isinstance(row, dict)
            or not isinstance(row.get("title"), str)
            or not row["title"].strip()
        ):
            raise OfficialFormatError("官網公告列表缺少標題。")
        day = (
            published_date(row.get("startDate"))
            if isinstance(row.get("startDate"), str)
            else None
        )
        if day is None:
            raise OfficialFormatError("官網公告列表缺少公告日。")
        link = urljoin(
            ORIGIN,
            row.get("urlLink") or "/bulletin?bid=" + str(row.get("bullentinId")),
        )
        try:
            url = announcement_url(link)
        except ValueError:
            if should_alert(row["title"]):
                logger.warning(
                    "Skipped unsupported notice alert link: title=%s url=%s",
                    redact_error_message(row["title"].strip(), secrets),
                    redact_error_message(link, secrets),
                )
            continue
        result[url] = {"url": url, "title": row["title"].strip(), "published_date": day}
    if rows and not result:
        raise OfficialFormatError("官網公告列表連結格式已變更。")
    return list(result.values())
