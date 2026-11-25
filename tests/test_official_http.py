"""Official fetch protocol and URL policy, with no real HTTP requests."""

import json

import pytest

from app.official_http import (
    MAX_BYTES,
    OfficialFormatError,
    OfficialHTTP,
    OfficialHTTPError,
    Reply,
    announcement_url,
    fetch_announcement,
)


class FakeHTTP:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []
        self.before_request = lambda: None

    def request(self, method, url, **kwargs):
        self.before_request()
        self.calls.append((method, url, kwargs))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def reply(body, status=200, headers=()):
    return Reply(
        status, body.encode() if isinstance(body, str) else body, list(headers)
    )


def bulletin(title="版本更新內容", content="<p>Official text</p>"):
    return [
        reply(
            '<input name="__RequestVerificationToken" value="token">',
            headers=[("Set-Cookie", "a=1; secure"), ("Set-Cookie", "b=2; path=/")],
        ),
        reply(
            json.dumps(
                {
                    "data": {
                        "myDataSet": {
                            "table": {
                                "title": title,
                                "content": content,
                                "startDate": "2026/11/25 12:00",
                            }
                        }
                    }
                }
            )
        ),
    ]


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (
            "https://maplestory.beanfun.com/BULLETIN/?bid=001&x=y#top",
            "https://maplestory.beanfun.com/bulletin?bid=001",
        ),
        (
            "https://maplestory-event.beanfun.com/EventAD/EventAD?EVENTADID=19129",
            "https://beanfun-event.beanfun.com/EventAD_Mobile/EventAD?eventAdId=19129",
        ),
        (
            "https://beanfun-event.beanfun.com/eventad_mobile/eventad/?eventAdId=3",
            "https://beanfun-event.beanfun.com/EventAD_Mobile/EventAD?eventAdId=3",
        ),
        (
            "https://maplestory-event.beanfun.com/Event/E12345678/Index/?x=y#part",
            "https://maplestory-event.beanfun.com/Event/E12345678/Index",
        ),
    ],
)
def test_node_url_normalization(url, expected):
    assert announcement_url(url) == expected


@pytest.mark.parametrize(
    "url",
    [
        "http://maplestory.beanfun.com/bulletin?bid=1",
        "https://evil.example/bulletin?bid=1",
        "https://tw.hicdn.beanfun.com.evil.example/index.html",
        "https://evil.example/?url=https://tw.hicdn.beanfun.com/index.html",
        "https://user:password@maplestory.beanfun.com/bulletin?bid=1",
        "https://maplestory.beanfun.com:443/bulletin?bid=1",
        "https://maplestory.beanfun.com:123/bulletin?bid=1",
        "https://maplestory.beanfun.com/bulletin",
        "https://maplestory.beanfun.com/bulletin?bid=abc",
        "/bulletin?bid=1",
        "//maplestory.beanfun.com/bulletin?bid=1",
        "not a URL",
        "",
        "https://beanfun-event.beanfun.com/EventAD/EventAD?eventAdId=x",
        "https://beanfun-event.beanfun.com/Event/E12345678/Index",
        "https://maplestory-event.beanfun.com/Event/E123/Index",
        "https://maplestory.beanfun.com.evil.example/bulletin?bid=1",
        "https://maplestory.beanfun.com/other?bid=1",
        "https://maplestory.beanfun.com/bulletin?BID=1",
        "https://maplestory.beanfun.com/bulletin?bid=１２",
        "https://maplestory.beanfun.com\\@evil.example/bulletin?bid=1",
        "https://maplestory.beanfun.com/bulletin?bid=1\n",
    ],
)
def test_reject_unsupported_urls(url):
    with pytest.raises(ValueError) as error:
        announcement_url(url)
    assert str(error.value) == "請提供新楓之谷官方公告或活動專頁網址。"


@pytest.mark.parametrize(
    "url",
    [
        "https://tw.hicdn.beanfun.com/beanfun/MapleStory/Event/index.html",
        "https://TW.HICDN.BEANFUN.COM/index.html",
        "http://tw.hicdn.beanfun.com/index.html",
    ],
)
def test_entry_page_host_has_specific_guidance(url):
    with pytest.raises(ValueError) as error:
        announcement_url(url)
    assert str(error.value) == (
        "這是活動入口頁，不是單篇公告。請改貼頁面中各公告的連結"
        "（例如 beanfun-event 或 maplestory-event 開頭的網址）。"
    )


def test_bulletin_session_cookie_token_and_content():
    fake = FakeHTTP(*bulletin())
    result = fetch_announcement("https://maplestory.beanfun.com/bulletin?bid=1", fake)
    assert (
        result["html"]
        == '<article class="bulletin_main"><p>Official text</p></article>'
    )
    assert result["date"] == "2026/11/25 12:00"
    method, url, kwargs = fake.calls[1]
    assert method == "POST" and url.endswith("?handler=BulletinDetail")
    assert kwargs["data"] == b"Bid=1"
    assert kwargs["headers"]["Cookie"] == "a=1; b=2"
    assert kwargs["headers"]["X-CSRF-TOKEN"] == "token"


@pytest.mark.parametrize(
    "responses",
    [
        [reply("<p>No token</p>")],
        [*bulletin()[:1], reply("not json")],
        [*bulletin()[:1], reply('{"data":{"myDataSet":{}}}')],
        [
            *bulletin()[:1],
            reply('{"data":{"myDataSet":{"table":{"title":"","content":""}}}}'),
        ],
    ],
)
def test_bulletin_format_changes(responses):
    with pytest.raises(OfficialFormatError):
        fetch_announcement(
            "https://maplestory.beanfun.com/bulletin?bid=1", FakeHTTP(*responses)
        )


@pytest.mark.parametrize(
    "response",
    [reply("Redirect", 302), reply("Bad", 500), reply(b"x" * (MAX_BYTES + 1))],
)
def test_status_redirects_and_size_limit(response):
    fake = FakeHTTP(response)
    with pytest.raises(OfficialHTTPError):
        fetch_announcement(
            "https://maplestory-event.beanfun.com/Event/E12345678/Index", fake
        )
    assert len(fake.calls) == 1


def test_real_network_is_blocked_by_test_guard():
    with pytest.raises(AssertionError, match="Real network is disabled"):
        fetch_announcement(
            "https://maplestory-event.beanfun.com/Event/E12345678/Index", OfficialHTTP()
        )


@pytest.mark.parametrize("declared", [None, str(MAX_BYTES + 1)])
def test_default_transport_bounds_body_and_uses_twelve_second_timeout(
    monkeypatch, declared
):
    from types import SimpleNamespace

    import app.official_http as module

    calls, sizes, timeouts = [], [], []

    class Response:
        status = 200
        remaining = MAX_BYTES + 1000

        def getheader(self, key):
            return declared

        def getheaders(self):
            return []

        def read1(self, size):
            sizes.append(size)
            chunk = b"x" * min(size, self.remaining)
            self.remaining -= len(chunk)
            return chunk

    class Connection:
        sock = SimpleNamespace(settimeout=timeouts.append)

        def __init__(self, host, timeout):
            calls.append((host, timeout))

        def connect(self):
            pass

        def request(self, *args, **kwargs):
            calls.append(args)

        def getresponse(self):
            return Response()

        def close(self):
            calls.append("closed")

    monkeypatch.setattr(module.http.client, "HTTPSConnection", Connection)
    with pytest.raises(OfficialHTTPError, match="5 MB"):
        fetch_announcement(
            "https://maplestory-event.beanfun.com/Event/E12345678/Index", OfficialHTTP()
        )
    assert calls[0] == ("maplestory-event.beanfun.com", 12) and calls[-1] == "closed"
    assert all(0 < seconds <= 12 for seconds in timeouts)
    assert sum(sizes) == (MAX_BYTES + 1 if declared is None else 0)


def test_default_transport_has_total_deadline(monkeypatch):
    from types import SimpleNamespace

    import app.official_http as module

    moments = iter([0, 13])
    closed = []
    monkeypatch.setattr(module.time, "monotonic", lambda: next(moments))
    monkeypatch.setattr(
        module.http.client,
        "HTTPSConnection",
        lambda *a, **k: SimpleNamespace(
            connect=lambda: None,
            sock=SimpleNamespace(settimeout=lambda value: None),
            close=lambda: closed.append(True),
        ),
    )
    with pytest.raises(TimeoutError, match="12 seconds"):
        OfficialHTTP().request(
            "GET", "https://maplestory-event.beanfun.com/Event/E12345678/Index"
        )
    assert closed == [True]


@pytest.mark.parametrize("table", ["watches", "correction_versions"])
def test_source_writer_rejects_personal_rows_before_sql(table):
    from app.row_writer import write_rows

    with pytest.raises(ValueError, match="personal data"):
        write_rows(None, {table: {("id",): {"id": "id"}}})
