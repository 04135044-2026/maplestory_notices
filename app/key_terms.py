"""Escape fact text and emphasize deterministic player-facing constraints."""

import re

from markupsafe import Markup, escape

from app.resets import reset_spans

NUMBER = r"(?:[\d,]+|[零〇一二三四五六七八九十百千萬兩]+)"
CYCLE = r"(?:每天|每日(?!任務)|一天|每週(?!任務)|一週|每月)"
# Unicode word characters exclude punctuation; also exclude Arabic/Chinese digits.
VERB = r"[^\W\d_零〇一二三四五六七八九十百千萬兩]"
LIMIT = (
    rf"(?:最多(?:可以|只能|可)?(?:各)?{VERB}{{0,4}}"
    rf"|只[能可](?:參與|完成)?|僅限{VERB}{{0,4}})"
)
KEY_TERM_RULES = (
    re.compile(
        r"(?:(?<=以)(?:帳號|角色|伺服器|世界)(?=為單位)"
        r"|(?<=每個)(?:帳號|角色|伺服器|世界)"
        r"|(?<=僅能以一個)(?:帳號|角色|伺服器|世界))"
    ),
    re.compile(rf"(?:{CYCLE}|活動期間(?=最多|只[能可]))?{LIMIT}\s*{NUMBER}\s*[次個份]"),
    re.compile(rf"(?:限領|僅能{VERB}{{1,4}})\s*{NUMBER}\s*次"),
    re.compile(rf"{CYCLE}(?!BOSS|數量|(?:可)?(?:簽到|完成|參與|領取|購買|發動)?次數)"),
    re.compile(rf"活動期間(?=\s*{NUMBER}\s*[次個份])"),
    re.compile(
        rf"(?:{CYCLE}|活動期間(?=\s*{NUMBER}\s*[次個份]))"
        rf"[^，,。；;、\n]*?(?P<term>{NUMBER}\s*[次個份])(?![角色帳號世界])"
    ),
    re.compile(rf"(?:狩獵|消滅)\s*(?P<term>{NUMBER}\s*隻\s*(?:等級範圍)?怪物)"),
    re.compile(r"隔天初始化"),
)


def key_term_spans(text, label):
    if label not in {"參加資格", "步驟", "限制"}:
        return []
    # Button names are literal source text, not constraints. Mask to keep offsets.
    buttons = [match.span() for match in re.finditer(r"【[^】]*】", text)]
    searchable = re.sub(r"【[^】]*】", lambda m: " " * len(m[0]), text)
    spans = list(reset_spans(searchable))
    for rule in KEY_TERM_RULES:
        for match in rule.finditer(searchable):
            spans.append(
                match.span("term") if "term" in rule.groupindex else match.span()
            )
    if label == "參加資格":
        pattern = (
            r"(?i:Lv)\s*\d+(?:\s*[~～－–-]\s*\d+)?(?:以上|以下)?"
            r"|\d+\s*(?:等級|級)(?:以上|以下)?"
            r"|等級\s*\d+(?:以上|以下)?"
        )
        for match in re.finditer(pattern, searchable):
            prefix = re.split(r"[，,。；;\n：:]", searchable[: match.start()])[-1]
            if not re.search(r"技能[^，,。；;\n]*$", prefix):
                spans.append(match.span())
    merged = []
    for start, end in sorted(spans):
        if any(
            start < button_end and end > button_start
            for button_start, button_end in buttons
        ):
            continue
        # Adjacent terms stay separate: cycles and counts are distinct concepts.
        if merged and start < merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    return merged


def highlight_key_terms(text, label):
    """Return safe HTML, preserving every character and allowing only three labels."""
    merged = key_term_spans(text, label)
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


def highlight_reward_sentence(fact):
    """Escape first and match longest literal names once, avoiding nested markup."""
    text, names = fact["text"], fact["reward_names"]
    prefix = Markup(" ").join(
        Markup("<strong>{}</strong>").format(n) for n in names if n not in text
    )
    pattern = "|".join(
        re.escape(n) for n in sorted(set(names), key=len, reverse=True) if n
    )
    pieces, cursor = [], 0
    for match in re.finditer(pattern, text) if pattern else []:
        pieces.extend(
            [
                highlight_key_terms(text[cursor : match.start()], "步驟"),
                Markup("<strong>{}</strong>").format(match[0]),
            ]
        )
        cursor = match.end()
    pieces.append(highlight_key_terms(text[cursor:], "步驟"))
    return prefix + (Markup(" ") if prefix else Markup("")) + Markup("").join(pieces)
