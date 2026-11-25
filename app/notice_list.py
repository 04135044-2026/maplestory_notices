"""Collect a bounded official list using caller-supplied HTTP and time."""

import math
from datetime import timedelta
from urllib.parse import urljoin

from app.discovery import capture_failure, classification, published_date
from app.official_http import (
    ORIGIN,
    OfficialFormatError,
    announcement_url,
    official_session,
)
from app.periods import TAIPEI


def discovery_window(now):
    if now.tzinfo is None:
        raise ValueError("Discovery requires a timezone-aware clock")
    end = now.astimezone(TAIPEI).date()
    return {"start": end - timedelta(days=89), "end": end}


def collect_announcements(http, now):
    window = discovery_window(now)
    candidates, pages, failure = {}, 0, None
    try:
        post = official_session(http, "/main")
        previous = None
        for page in range(1, 61):
            result = post(
                "/main?handler=BulletinProxy",
                {"Kind": "0", "Page": str(page), "method": "0", "PageSize": "10"},
            )
            rows = result.get("table")
            raw_total = (result.get("systemTable") or {}).get("totalPage")
            try:
                total = float(raw_total)
            except (ValueError, TypeError):
                total = float("nan")
            if (
                not isinstance(rows, list)
                or not rows
                or isinstance(raw_total, bool)
                or not math.isfinite(total)
                or not total.is_integer()
                or total < page
                or not all(isinstance(r, dict) for r in rows)
            ):
                raise OfficialFormatError("列表資料缺漏或頁數異常。")
            dates = [
                published_date(row.get("startDate"))
                if isinstance(row.get("startDate"), str)
                else None
                for row in rows
            ]
            for index, value in enumerate(dates):
                before = dates[index - 1] if index else previous
                if value is None or before is not None and value > before:
                    raise OfficialFormatError("列表日期缺漏或順序改變。")
            for row, value in zip(rows, dates, strict=True):
                if not window["start"] <= value <= window["end"]:
                    continue
                title = str(row.get("title") or "").strip()
                try:
                    url = announcement_url(
                        urljoin(
                            ORIGIN,
                            row.get("urlLink")
                            or "/bulletin?bid=" + str(row.get("bullentinId")),
                        )
                    )
                except ValueError:
                    continue
                if not title:
                    raise OfficialFormatError("列表公告缺少標題。")
                candidates[url] = {
                    "url": url,
                    "title": title,
                    "date": value.isoformat(),
                    "kind": classification(url, title),
                }
            pages += 1
            previous = dates[-1]
            if previous < window["start"] or page == total:
                break
        else:
            raise OfficialFormatError("已達本次列表檢查上限（60 頁）。")
    except Exception as cause:
        import logging

        logging.getLogger(__name__).exception("Official notice list check failed")
        failure = capture_failure(cause)
        failure["public_message"] = (
            str(cause)
            if isinstance(cause, OfficialFormatError)
            else "官網列表檢查未完成，請稍後再試。"
        )
    return {
        **window,
        "pages": pages,
        "candidates": list(candidates.values()),
        "failure": failure,
    }
