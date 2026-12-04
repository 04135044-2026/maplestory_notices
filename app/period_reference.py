"""Conservative year inference from publication metadata, never capture time."""

import re
from datetime import date, datetime, timedelta
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup

from app.node_backup.html import IMAGE_HOSTS


def reference_date(html, published=None):
    if published:
        try:
            return date.fromisoformat(str(published)[:10])
        except ValueError:
            pass
    candidates = []
    for img in BeautifulSoup(html, "html.parser").select("img[src]"):
        try:
            url = urlsplit(img["src"])
            match = re.search(r"/WebImage/(\d{13})(?!\d)", url.path)
            if (
                url.scheme == "https"
                and url.hostname in IMAGE_HOSTS
                and not url.username
                and not url.password
                and url.port in (None, 443)
                and match
            ):
                candidates.append(
                    datetime.fromtimestamp(
                        int(match[1]) / 1000, ZoneInfo("Asia/Taipei")
                    ).date()
                )
        except (ValueError, OSError, OverflowError):
            continue
    return max(candidates) if candidates else None


def inferred_range(source, reference):
    from app.periods import SOURCE_DATE, date_range

    if not source or not reference:
        return {"source": source}
    matches = list(SOURCE_DATE.finditer(source["text"]))
    if len(matches) != 2 or any(m[1] for m in matches):
        return {"source": source}
    starts = []
    for year in range(reference.year - 1, reference.year + 2):
        try:
            start = date(year, int(matches[0][2]), int(matches[0][3]))
            if (
                reference - timedelta(days=45)
                <= start
                <= reference + timedelta(days=90)
            ):
                starts.append(start)
        except ValueError:
            continue
    if len(starts) != 1:
        return {"source": source}
    start = starts[0]
    try:
        end = date(start.year, int(matches[1][2]), int(matches[1][3]))
        if end < start:
            end = end.replace(year=end.year + 1)
    except ValueError:
        return {"source": source}
    value = source["text"]
    for match, day in reversed(list(zip(matches, (start, end), strict=True))):
        value = value[: match.start()] + str(day.year) + "/" + value[match.start() :]
    result = date_range({**source, "text": value}, [])
    result["source"] = source
    return result
