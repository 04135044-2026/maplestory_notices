"""Shared single-user POST and local return-path rules (ADR-0003)."""

import re

from fastapi import HTTPException, Request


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
    if re.fullmatch(r"/(?:watch|activities/[a-zA-Z0-9_-]+|\?[^\r\n]*|)", value):
        return value
    return "/watch"
