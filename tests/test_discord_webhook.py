"""Discord transport policy and payloads use fake HTTP and synthetic URLs."""

import json
from datetime import date
from types import SimpleNamespace

import pytest
from test_official_http import FakeHTTP, reply

from app import discord_webhook as delivery
from app.config import Settings
from app.discord_webhook import DiscordWebhook, RateLimited, checked_webhook, message
from app.error_redaction import MASK, redact_error_message

WEBHOOK = "https://discord.com/api/webhooks/12345/synthetic-fake-token"
NOTICE = dict(
    title="維護 @everyone <@123>",
    times=["11:00～13:00"],
    published_date=date(2026, 12, 3),
    url="https://maplestory.beanfun.com/bulletin?bid=84408",
    is_update=False,
)


@pytest.mark.parametrize(
    "url",
    [WEBHOOK, WEBHOOK.replace("discord.com", "discordapp.com"), WEBHOOK + "?wait=true"],
)
def test_only_official_webhooks_are_accepted_and_settings_are_secret(url):
    assert checked_webhook(url) == url
    settings = Settings(
        _env_file=None,
        maple_py_database_url=None,
        maple_test_database_url=None,
        discord_webhook_url=url,
    )
    assert url not in repr(settings) and "synthetic-fake-token" not in repr(settings)
    assert settings.discord_webhook_url.get_secret_value() == url


@pytest.mark.parametrize(
    "url",
    [
        WEBHOOK.replace("https:", "http:"),
        WEBHOOK.replace("discord.com", "discord.com.evil.test"),
        WEBHOOK.replace("discord.com", "user@discord.com"),
        WEBHOOK.replace("discord.com", "discord.com:443"),
        WEBHOOK.replace("/api/webhooks/", "/other/"),
        WEBHOOK + "#fragment",
        WEBHOOK + "\n",
        "https://[",
        "https://127.0.0.1/api/webhooks/1/token",
    ],
)
def test_rejects_non_official_routes_without_echoing_credentials(url):
    with pytest.raises(ValueError) as error:
        checked_webhook(url)
    assert "synthetic-fake-token" not in str(error.value)


def test_payload_mentions_disabled_and_update_and_fallback_text():
    http = FakeHTTP(reply(b"", 204), reply(b"{}"))
    sender = DiscordWebhook(WEBHOOK, http)
    sender.send(**NOTICE)
    payload = json.loads(http.calls[0][2]["data"])
    assert payload["allowed_mentions"] == {"parse": []}
    assert payload["content"] == (
        "🔧 新楓之谷官網新公告\n《維護 @everyone <@123>》\n時間：11:00～13:00\n"
        "公告日：2026/12/03\n官方公告 ↗ https://maplestory.beanfun.com/bulletin?bid=84408"
    )
    assert WEBHOOK not in payload["content"] and WEBHOOK not in repr(sender)
    sender.send(**{**NOTICE, "is_update": True, "times": []})
    content = json.loads(http.calls[1][2]["data"])["content"]
    assert content.startswith("🔁 公告更新") and "時間：請見官方公告" in content
    assert message(**{**NOTICE, "times": ["a", "b", "c", "d"]}).count("時間：") == 3


def test_discord_429_is_returned_without_sleep_or_inline_retry():
    http = FakeHTTP(reply('{"retry_after": 2.5}', 429))
    with pytest.raises(RateLimited) as error:
        DiscordWebhook(WEBHOOK, http).send(**NOTICE)
    assert error.value.retry_after == 2.5 and len(http.calls) == 1


def test_test_message_is_distinct_and_has_no_notice_fields():
    http = FakeHTTP(reply(b"", 204))
    DiscordWebhook(WEBHOOK, http).send_test()
    payload = json.loads(http.calls[0][2]["data"])
    assert payload["content"] == "🧪 測試訊息：Discord 通知設定成功"
    assert payload["allowed_mentions"] == {"parse": []}
    assert all(
        word not in payload["content"]
        for word in ("新公告", "時間", "公告日", "http", "官方公告")
    )


@pytest.mark.parametrize("status", [302, 500])
def test_no_redirect_or_response_body_leak(status):
    http = FakeHTTP(reply(WEBHOOK, status, [("Location", WEBHOOK)]))
    with pytest.raises(RuntimeError) as error:
        DiscordWebhook(WEBHOOK, http).send(**NOTICE)
    assert len(http.calls) == 1 and WEBHOOK not in str(error.value)


def test_redaction_covers_unknown_webhooks_and_configured_value(monkeypatch):
    other = WEBHOOK.replace("12345", "67890").replace("discord.com", "discordapp.com")
    monkeypatch.setenv("DISCORD_WEBHOOK_URL", "configured-synthetic-value")
    result = redact_error_message(f"failed {other} configured-synthetic-value")
    assert other not in result and "synthetic-fake-token" not in result
    assert "configured-synthetic-value" not in result and MASK in result
    assert redact_error_message(result) == result


def test_real_transport_is_bounded_and_closes_without_following_redirects(monkeypatch):
    calls, closed, limits = [], [], []
    chunks = [b"x", b""]

    class Connection:
        def __init__(self, host, timeout):
            assert host == "discord.com" and timeout == 12
            self.sock = SimpleNamespace(settimeout=limits.append)

        def connect(self):
            pass

        def request(self, *args, **kwargs):
            calls.append((args, kwargs))

        def getresponse(self):
            return SimpleNamespace(
                status=302,
                read1=lambda _: chunks.pop(0),
                getheaders=lambda: [("Location", WEBHOOK)],
            )

        def close(self):
            closed.append(True)

    monkeypatch.setattr(delivery.http.client, "HTTPSConnection", Connection)
    with pytest.raises(RuntimeError, match="HTTP 302"):
        DiscordWebhook(WEBHOOK).send(**NOTICE)
    assert len(calls) == 1 and closed and all(0 < n <= 12 for n in limits)
    monkeypatch.setattr(delivery, "MAX_REPLY_BYTES", 4)
    chunks[:] = [b"12345"]
    with pytest.raises(RuntimeError, match="大小上限"):
        DiscordWebhook(WEBHOOK).send(**NOTICE)
    assert len(closed) == 2
    ticks = iter([0, 13])
    monkeypatch.setattr(
        delivery, "time", SimpleNamespace(monotonic=lambda: next(ticks))
    )
    with pytest.raises(TimeoutError):
        DiscordWebhook(WEBHOOK).send(**NOTICE)
    assert len(closed) == 3 and len(calls) == 2
