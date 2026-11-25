"""Bounded, redirect-free official HTTP; replace request() in offline tests."""

import http.client
import json
import re
import time
from dataclasses import dataclass
from urllib.parse import parse_qsl, urlencode, urlsplit

from bs4 import BeautifulSoup

from app.node_backup.catalog import event_title

ORIGIN = "https://maplestory.beanfun.com"
EVENT_HOSTS = {"maplestory-event.beanfun.com", "beanfun-event.beanfun.com"}
HOSTS = EVENT_HOSTS | {"maplestory.beanfun.com"}
MAX_BYTES = 5 * 1024 * 1024


class OfficialFormatError(ValueError):
    pass


class OfficialHTTPError(RuntimeError):
    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


def checked_url(value):
    if (
        not isinstance(value, str)
        or any(ord(c) < 32 or ord(c) == 127 for c in value)
        or "\\" in value
    ):
        raise ValueError("請提供新楓之谷官方公告或活動專頁網址。")
    try:
        url = urlsplit(value.strip())
        hostname = url.hostname
    except ValueError:
        raise ValueError("請提供新楓之谷官方公告或活動專頁網址。") from None
    if hostname == "tw.hicdn.beanfun.com":
        raise ValueError(
            "這是活動入口頁，不是單篇公告。請改貼頁面中各公告的連結"
            "（例如 beanfun-event 或 maplestory-event 開頭的網址）。"
        )
    if (
        url.scheme != "https"
        or hostname not in HOSTS
        or url.username is not None
        or url.password is not None
        or ":" in url.netloc
    ):
        raise ValueError("請提供新楓之谷官方公告或活動專頁網址。")
    return url


def announcement_url(value):
    url = checked_url(value)
    params = parse_qsl(url.query, keep_blank_values=True)
    event_id = next((v for k, v in params if k.lower() == "eventadid"), "")
    bid = next((v for k, v in params if k == "bid"), "")
    if (
        url.hostname in EVENT_HOSTS
        and re.fullmatch(r"/(?:eventad_mobile|eventad)/eventad/?", url.path, re.I)
        and re.fullmatch(r"[0-9]+", event_id)
    ):
        return (
            "https://beanfun-event.beanfun.com/EventAD_Mobile/EventAD?eventAdId="
            + event_id
        )
    if (
        url.hostname == "maplestory.beanfun.com"
        and re.fullmatch(r"/bulletin/?", url.path, re.I)
        and re.fullmatch(r"[0-9]+", bid)
    ):
        return ORIGIN + "/bulletin?bid=" + bid
    if url.hostname == "maplestory-event.beanfun.com" and re.fullmatch(
        r"/Event/E[0-9]{8}/Index/?", url.path, re.I
    ):
        return "https://" + url.hostname + url.path.rstrip("/")
    raise ValueError("請提供新楓之谷官方公告或活動專頁網址。")


@dataclass
class Reply:
    status: int
    body: bytes
    headers: list[tuple[str, str]]


class OfficialHTTP:
    def request(self, method, url, *, headers=None, data=None):
        parsed = checked_url(url)
        connection = http.client.HTTPSConnection(parsed.hostname, timeout=12)
        deadline = time.monotonic() + 12

        def remaining():
            seconds = deadline - time.monotonic()
            if seconds <= 0:
                raise TimeoutError("Official HTTP request exceeded 12 seconds")
            return seconds

        try:
            connection.connect()
            stream_socket = connection.sock
            stream_socket.settimeout(remaining())
            connection.request(
                method,
                parsed.path + ("?" + parsed.query if parsed.query else ""),
                body=data,
                headers=headers or {},
            )
            stream_socket.settimeout(remaining())
            response = connection.getresponse()
            length = response.getheader("Content-Length")
            if length and int(length) > MAX_BYTES:
                raise OfficialHTTPError("官網回應超過 5 MB 上限。")
            body = bytearray()
            while len(body) <= MAX_BYTES:
                stream_socket.settimeout(remaining())
                chunk = response.read1(min(65536, MAX_BYTES + 1 - len(body)))
                if not chunk:
                    break
                body.extend(chunk)
            return Reply(response.status, bytes(body), response.getheaders())
        finally:
            connection.close()


def request_official(http, method, target, **kwargs):
    checked_url(target)
    reply = http.request(method, target, **kwargs)
    if not 200 <= reply.status < 300:
        raise OfficialHTTPError(f"官網回應 HTTP {reply.status}。", status=reply.status)
    if len(reply.body) > MAX_BYTES:
        raise OfficialHTTPError("官網回應超過 5 MB 上限。")
    return reply


def official_session(http, path):
    session = request_official(http, "GET", ORIGIN + path)
    soup = BeautifulSoup(session.body.decode("utf-8", errors="replace"), "html5lib")
    token = soup.select_one('input[name="__RequestVerificationToken"]')
    cookie = "; ".join(
        value.split(";", 1)[0]
        for key, value in session.headers
        if key.lower() == "set-cookie"
    )
    if not token or not token.get("value") or not cookie:
        raise OfficialFormatError("官網公告表單格式已變更。")

    def post(handler, params):
        reply = request_official(
            http,
            "POST",
            ORIGIN + handler,
            headers={
                "Cookie": cookie,
                "X-CSRF-TOKEN": token["value"],
                "Content-Type": "application/x-www-form-urlencoded",
            },
            data=urlencode(params).encode(),
        )
        try:
            result = json.loads(reply.body)["data"]["myDataSet"]
            if not isinstance(result, dict):
                raise ValueError("Official dataset must be an object")
            return result
        except (ValueError, KeyError, TypeError) as cause:
            raise OfficialFormatError("官網公告回應格式已變更。") from cause

    return post


def fetch_announcement(url, http):
    url = announcement_url(url)
    parsed = urlsplit(url)
    if parsed.hostname == "maplestory.beanfun.com":
        bid = dict(parse_qsl(parsed.query))["bid"]
        post = official_session(http, "/bulletin?bid=" + bid)
        result = post("/bulletin?handler=BulletinDetail", {"Bid": bid})
        try:
            table = result["table"]
            title, content = table["title"], table["content"]
            if (
                not isinstance(title, str)
                or not title
                or not isinstance(content, str)
                or not content
            ):
                raise ValueError("Bulletin title and content must be nonempty strings")
            if table.get("startDate") is not None and not isinstance(
                table["startDate"], str
            ):
                raise ValueError("Bulletin startDate must be text")
        except (ValueError, KeyError, TypeError) as cause:
            raise OfficialFormatError("官網公告回應格式已變更。") from cause
        return {
            "title": title,
            "date": table.get("startDate"),
            "html": '<article class="bulletin_main">' + content + "</article>",
        }
    reply = request_official(http, "GET", url)
    html = reply.body.decode("utf-8", errors="replace")
    soup = BeautifulSoup(html, "html5lib")
    if not soup.body or (
        not soup.body.get_text(strip=True) and not soup.body.select("img")
    ):
        raise OfficialFormatError("官網未提供公告正文。")
    title = event_title(soup) or (soup.title.get_text().strip() if soup.title else "")
    return {"title": title or "官方公告", "html": html}
