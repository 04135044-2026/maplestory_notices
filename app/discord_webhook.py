"""Replaceable notification sender and bounded, redirect-free Discord transport."""

import http.client
import json
import math
import re
import time
from typing import Protocol
from urllib.parse import urlsplit

from pydantic import SecretStr

from app.official_http import Reply

MAX_REPLY_BYTES = 65536
TEST_MESSAGE = "🧪 測試訊息：Discord 通知設定成功"


def checked_webhook(value):
    if (
        not isinstance(value, str)
        or any(ord(c) < 33 or ord(c) == 127 for c in value)
        or "\\" in value
    ):
        raise ValueError("請設定有效的 Discord 官方 Webhook 網址。")
    try:
        parsed = urlsplit(value)
        valid = (
            parsed.scheme == "https"
            and parsed.netloc in {"discord.com", "discordapp.com"}
            and not parsed.fragment
            and re.fullmatch(r"/api/webhooks/[0-9]+/[A-Za-z0-9._-]+/?", parsed.path)
        )
    except ValueError:
        valid = False
    if not valid:
        raise ValueError("請設定有效的 Discord 官方 Webhook 網址。")
    return value


def message(*, title, times, published_date, url, is_update):
    heading = "🔁 公告更新" if is_update else "🔧 新楓之谷官網新公告"
    timing = "\n".join("時間：" + value for value in times[:3]) or "時間：請見官方公告"
    return (
        f"{heading}\n《{title}》\n{timing}\n"
        f"公告日：{published_date:%Y/%m/%d}\n官方公告 ↗ {url}"
    )


class AlertSender(Protocol):
    def send(self, *, title, times, published_date, url, is_update): ...
    def send_test(self): ...


class RateLimited(RuntimeError):
    def __init__(self, retry_after):
        super().__init__("Discord HTTP 429；延後至下次檢查重試。")
        self.retry_after = retry_after


class DiscordHTTP:
    def request(self, method, url, *, headers=None, data=None):
        parsed = urlsplit(checked_webhook(url))
        connection = http.client.HTTPSConnection(parsed.hostname, timeout=12)
        deadline = time.monotonic() + 12

        def remaining():
            seconds = deadline - time.monotonic()
            if seconds <= 0:
                raise TimeoutError("Discord HTTP request exceeded 12 seconds")
            return seconds

        try:
            connection.connect()
            stream = connection.sock
            stream.settimeout(remaining())
            connection.request(
                method,
                parsed.path + ("?" + parsed.query if parsed.query else ""),
                body=data,
                headers=headers or {},
            )
            stream.settimeout(remaining())
            response = connection.getresponse()
            body = bytearray()
            while len(body) <= MAX_REPLY_BYTES:
                stream.settimeout(remaining())
                chunk = response.read1(min(65536, MAX_REPLY_BYTES + 1 - len(body)))
                if not chunk:
                    break
                body.extend(chunk)
            if len(body) > MAX_REPLY_BYTES:
                raise RuntimeError("Discord 回應超過大小上限。")
            return Reply(response.status, bytes(body), response.getheaders())
        finally:
            connection.close()


class DiscordWebhook:
    def __init__(self, url, http=None):
        self._url = SecretStr(checked_webhook(url))
        self.http = http if http is not None else DiscordHTTP()

    @property
    def redaction_secrets(self):
        return (self._url.get_secret_value(),)

    def send(self, **notice):
        self._send_content(message(**notice))

    def send_test(self):
        self._send_content(TEST_MESSAGE)

    def _send_content(self, content):
        if len(content) > 2000:
            raise ValueError("Discord 通知超過 2000 字元上限。")
        reply = self.http.request(
            "POST",
            self._url.get_secret_value(),
            headers={"Content-Type": "application/json"},
            data=json.dumps(
                {"content": content, "allowed_mentions": {"parse": []}},
                ensure_ascii=False,
            ).encode(),
        )
        if reply.status == 429:
            try:
                delay = json.loads(reply.body)["retry_after"]
                if isinstance(delay, bool):
                    raise ValueError("Invalid delay")
                delay = float(delay)
                if not math.isfinite(delay) or delay < 0:
                    raise ValueError("Invalid delay")
            except (ValueError, TypeError, KeyError):
                delay = 60
            raise RateLimited(delay)
        if not 200 <= reply.status < 300:
            raise RuntimeError(f"Discord 回應 HTTP {reply.status}。")
