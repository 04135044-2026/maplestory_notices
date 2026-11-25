"""Bounded list collection through the existing injectable CSRF transport."""

import json
from datetime import datetime
from urllib.parse import parse_qs

import pytest
from test_official_http import FakeHTTP, bulletin, reply

from app.notice_list import collect_announcements, discovery_window
from app.periods import FIXED_NOW


def row(bid, date="2026/10/22", title="版本更新內容"):
    return {"bullentinId": bid, "startDate": date, "title": title}


def page(rows, total=1):
    return reply(
        json.dumps(
            {
                "data": {
                    "myDataSet": {"table": rows, "systemTable": {"totalPage": total}}
                }
            }
        )
    )


@pytest.mark.parametrize(
    ("now", "start", "end"),
    [
        ("2026-10-21T15:59:59+00:00", "2026-07-24", "2026-10-21"),
        ("2026-10-21T16:00:00+00:00", "2026-07-25", "2026-10-22"),
    ],
)
def test_taipei_inclusive_ninety_day_window(now, start, end):
    result = discovery_window(datetime.fromisoformat(now))
    assert result["start"].isoformat() == start and result["end"].isoformat() == end


def test_multiple_pages_boundary_and_csrf_fields():
    fake = FakeHTTP(
        bulletin()[0],
        page([row(1), row(2, "2026/10/21")], 3),
        page([row(3, "2026/07/25"), row(4, "2026/07/24")], 3),
    )
    result = collect_announcements(fake, FIXED_NOW)
    assert result["pages"] == 2 and result["failure"] is None
    assert len(result["candidates"]) == 3
    assert len(fake.calls) == 3 and fake.calls[0][1].endswith("/main")
    params = parse_qs(fake.calls[1][2]["data"].decode())
    assert params == {"Kind": ["0"], "Page": ["1"], "method": ["0"], "PageSize": ["10"]}
    assert fake.calls[1][2]["headers"]["Cookie"] == "a=1; b=2"


@pytest.mark.parametrize(
    "bad",
    [
        page([row(2, None)], 2),
        page([row(2, "2026/10/23")], 2),
        page([row(2, title="")], 2),
        page([row(2)], 1),
        page([row(2)], 1.5),
        page([], 2),
        page([row(2)], None),
    ],
)
def test_list_failure_retains_previously_read_candidates(bad):
    fake = FakeHTTP(bulletin()[0], page([row(1)], 2), bad)
    result = collect_announcements(fake, FIXED_NOW)
    assert result["pages"] == 1
    assert [r["url"] for r in result["candidates"]] == [
        "https://maplestory.beanfun.com/bulletin?bid=1"
    ]
    assert (
        result["failure"]["error_type"]
        and result["failure"]["error_message"]
        and "Traceback" in result["failure"]["traceback"]
    )


def test_last_page_and_invalid_urls_are_skipped():
    invalid = {**row(2), "urlLink": "https://evil.example/test"}
    fake = FakeHTTP(bulletin()[0], page([row(1), invalid], "1"))
    result = collect_announcements(fake, FIXED_NOW)
    assert result["failure"] is None and len(result["candidates"]) == 1


def test_sixty_page_cap_keeps_all_collected_candidates():
    fake = FakeHTTP(
        bulletin()[0],
        *[page([row(i * 10 + j) for j in range(10)], 61) for i in range(60)],
    )
    result = collect_announcements(fake, FIXED_NOW)
    assert result["pages"] == 60 and len(result["candidates"]) == 600
    assert "60" in result["failure"]["public_message"] and len(fake.calls) == 61
