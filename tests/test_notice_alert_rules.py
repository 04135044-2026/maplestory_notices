"""Literal title and time rules; no website or Discord connections."""

from urllib.parse import parse_qs

import pytest
from test_notice_list import page, row
from test_official_http import FakeHTTP, bulletin

from app.notice_alert_rules import extract_times, first_page, should_alert
from app.official_http import OfficialFormatError


@pytest.mark.parametrize("title,warning", [("緊急維護", True), ("一般活動", False)])
def test_unsupported_link_is_skipped_with_selective_redacted_warning(
    caplog, title, warning
):
    bad = dict(
        row(20, title=title + " api_key=title-secret"),
        urlLink="https://example.invalid/promo?api_key=link-secret",
    )
    result = first_page(FakeHTTP(bulletin()[0], page([row(19), bad, row(21)])))
    assert [item["url"].split("=")[-1] for item in result] == ["19", "21"]
    records = [r for r in caplog.records if r.name == "app.notice_alert_rules"]
    assert len(records) == int(warning)
    if warning:
        assert records[0].levelname == "WARNING"
        assert title in caplog.text and "https://example.invalid/promo" in caplog.text
        assert "[已遮蔽]" in caplog.text
    assert "title-secret" not in caplog.text and "link-secret" not in caplog.text


def test_all_unsupported_links_fail_but_empty_list_is_valid():
    bad = dict(row(20), urlLink="https://example.invalid/promo")
    with pytest.raises(OfficialFormatError, match="^官網公告列表連結格式已變更。$"):
        first_page(FakeHTTP(bulletin()[0], page([bad, dict(bad, bullentinId=21)])))
    assert first_page(FakeHTTP(bulletin()[0], page([]))) == []


@pytest.mark.parametrize(
    "rows,message",
    [
        ({}, "列表格式"),
        (
            [dict(row(20, title=""), urlLink="https://example.invalid/promo")],
            "缺少標題",
        ),
        (
            [dict(row(20, date=None), urlLink="https://example.invalid/promo")],
            "缺少公告日",
        ),
        ([None], "缺少標題"),
    ],
)
def test_invalid_list_metadata_still_fails(rows, message):
    with pytest.raises(OfficialFormatError, match=message):
        first_page(FakeHTTP(bulletin()[0], page(rows)))


@pytest.mark.parametrize(
    "title,expected",
    [
        ("全伺服器臨時維護公告", True),
        ("延長維護", True),
        ("維護延長", True),
        ("改版維護", True),
        ("緊急維護", True),
        ("已知問題", True),
        ("錯誤修正", True),
        ("問題修正", True),
        ("登入異常", True),
        ("補償說明", True),
        ("例行維護及補償", False),
        ("例行維護", False),
        ("例行維護延長", True),
        ("週年活動公告", False),
    ],
)
def test_notification_title_rules(title, expected):
    assert should_alert(title) is expected


@pytest.mark.parametrize(
    "text,expected",
    [
        ("我們將於 12/04 (五) 11:00~13:00 進行維護", "12/04 (五) 11:00～13:00"),
        ("2026/12/04 11:00 ~ 13:00", "2026/12/04 11:00～13:00"),
        ("11:00~延長至15:00", "11:00～延長至15:00"),
        (
            "2026年12月04日 11：00 至 12/05 01：00",
            "2026年12月04日 11:00 至 12/05 01:00",
        ),
        ("１２／０４（五）１１：００～１３：００", "12/04(五)11:00～13:00"),
    ],
)
def test_time_ranges_preserve_only_official_text(text, expected):
    assert extract_times(f"<p>{text}</p>") == [expected]


def test_times_deduplicated_capped_and_missing_is_not_guessed():
    assert extract_times("公告日 2026/12/03，維護時間另行公告") == []
    assert extract_times("99:00~13:00，11:00~99:00") == []
    assert extract_times(
        "<p>11:00~13:00</p>" * 2
        + "<p>14:00~15:00</p><p>16:00~17:00</p><p>18:00~19:00</p>"
    ) == [
        "11:00～13:00",
        "14:00～15:00",
        "16:00～17:00",
    ]


def test_only_first_list_page_is_read_even_when_more_pages_exist():
    http = FakeHTTP(bulletin()[0], page([row(1)], total=999))
    result = first_page(http)
    assert len(result) == 1 and len(http.calls) == 2
    method, url, request = http.calls[1]
    assert method == "POST" and url.endswith("/main?handler=BulletinProxy")
    assert parse_qs(request["data"].decode()) == {
        "Kind": ["0"],
        "Page": ["1"],
        "method": ["0"],
        "PageSize": ["10"],
    }
