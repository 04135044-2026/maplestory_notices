"""Escape fact text and emphasize deterministic player-facing constraints."""

import re

from markupsafe import Markup, escape

from app.resets import reset_spans

NUMBER = r"(?:[\d,]+|[零〇一二三四五六七八九十百千萬兩]+)"
CYCLE = r"(?:每天|每日|一天|每週|一週|每月|活動期間)"
LIMIT = (
    r"(?:最多(?:可以|只能|可)?(?:各)?(?:完成|領取|獲得|紀錄|累積)?"
    r"|只[能可](?:參與|完成)?|僅限)"
)
KEY_TERM_RULES = (
    re.compile(
        r"(?:(?<=以)(?:帳號|角色|伺服器|世界)(?=為單位)"
        r"|(?<=每個)(?:帳號|角色|伺服器|世界)"
        r"|(?<=僅能以一個)(?:帳號|角色|伺服器|世界))"
    ),
    re.compile(rf"(?:{CYCLE})?{LIMIT}\s*{NUMBER}\s*[次個]"),
    re.compile(rf"{CYCLE}(?!BOSS|數量|(?:可)?(?:簽到|完成|參與|領取|購買|發動)?次數)"),
    re.compile(
        rf"{CYCLE}[^，,。；;、\n]*?(?P<term>{NUMBER}\s*[次個])(?![角色帳號世界])"
    ),
    re.compile(rf"(?:狩獵|消滅)\s*(?P<term>{NUMBER}\s*隻\s*(?:等級範圍)?怪物)"),
    re.compile(r"隔天初始化"),
)


def highlight_key_terms(text, label):
    """Return safe HTML, preserving every character and allowing only three labels."""
    if label not in {"參加資格", "步驟", "限制"}:
        return escape(text)
    spans = list(reset_spans(text))
    for rule in KEY_TERM_RULES:
        for match in rule.finditer(text):
            spans.append(
                match.span("term") if "term" in rule.groupindex else match.span()
            )
    merged = []
    for start, end in sorted(spans):
        # Adjacent terms stay separate: cycles and counts are distinct concepts.
        if merged and start < merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    pieces, cursor = [], 0
    for start, end in merged:
        pieces.extend(
            (
                escape(text[cursor:start]),
                Markup('<strong class="key-term">'),
                escape(text[start:end]),
                Markup("</strong>"),
            )
        )
        cursor = end
    pieces.append(escape(text[cursor:]))
    return Markup("").join(pieces)
