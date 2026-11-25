"""Shared single-user POST and local return-path rules (ADR-0003)."""

import re
from urllib.parse import parse_qs

from fastapi import HTTPException, Request


def require_private_page(request: Request):
    if request.app.state.read_only:
        raise HTTPException(404, "找不到這個頁面")


def urlencoded_form(max_bytes=16384):
    """Read request bytes asynchronously, before sync handlers perform SQL."""

    async def read(request: Request):
        if (
            request.headers.get("content-type", "").split(";")[0]
            != "application/x-www-form-urlencoded"
        ):
            raise HTTPException(415, "請使用 POST 表單")
        body = await request.body()
        if len(body) > max_bytes:
            raise HTTPException(413, "表單過大")
        return parse_qs(body.decode("utf-8", errors="replace"), keep_blank_values=True)

    return read


watch_form = urlencoded_form()
correction_form = urlencoded_form(65536)


def require_write(request: Request):
    if request.app.state.read_only:
        raise HTTPException(403, "目前為唯讀模式")
    site = request.headers.get("sec-fetch-site")
    if site is not None:
        allowed = site in {"same-origin", "none"}
    else:
        origin = request.headers.get("origin")
        allowed = origin is None or origin == str(request.base_url).rstrip("/")
    if not allowed:
        raise HTTPException(403, "不允許跨站寫入")


def safe_back(value):
    # Keep Node's route whitelist, with explicit rejection of URL controls.
    if any(ord(c) < 32 or ord(c) == 127 for c in value):
        return "/watch"
    if re.fullmatch(
        r"/(?:watch|discover(?:/[a-f0-9]{24})?|activities/[a-zA-Z0-9_-]+(?:/manage(?:\?method=[a-zA-Z0-9_-]+)?(?:#[a-zA-Z0-9_-]+)?)?|\?[^\r\n]*|)",
        value,
    ):
        return value
    return "/watch"
