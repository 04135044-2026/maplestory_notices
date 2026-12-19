"""Deterministic review hints; never modify a draft or request a model."""

import re
import unicodedata


def normalized(text):
    text = unicodedata.normalize("NFKC", text)
    return re.sub(r"(?<=\d),(?=\d{3}(?:\D|$))", "", text)


def numbers(text):
    return set(re.findall(r"\d+(?:\.\d+)?", normalized(text)))


def weekdays(text):
    return {
        day.replace("天", "日")
        for day in re.findall(
            r"(?<![一二三四五六七八九十\d])(?:週|周|星期)([一二三四五六日天])(?![次回個])",
            normalized(text),
        )
    }


def reward_name(text):
    return "".join(
        c
        for c in normalized(text)
        if not c.isspace() and not unicodedata.category(c).startswith(("P", "S"))
    )


def check_draft(record):
    blocks = {b["id"]: b["text"] for b in record["input"]["blocks"]}
    hints, used = [], set()
    for index, fact in enumerate(record.get("facts", [])):
        ids = fact["block_ids"]
        used.update(ids)
        cited = "\n".join(blocks.get(bid, "") for bid in ids)
        for code, missing in (
            ("number", numbers(fact["text"]) - numbers(cited)),
            ("weekday", weekdays(fact["text"]) - weekdays(cited)),
        ):
            if missing:
                hints.append(
                    {"code": code, "fact_index": index, "values": sorted(missing)}
                )
        if fact["kind"] == "reward" and reward_name(fact["text"]) not in reward_name(
            cited
        ):
            hints.append({"code": "reward", "fact_index": index})
        if fact["kind"] == "uncertain":
            hints.append({"code": "uncertain", "fact_index": index})
        if not ids or any(bid not in blocks for bid in ids):
            hints.append({"code": "citation", "fact_index": index})
    for bid, text in blocks.items():
        title = text.strip()
        if re.fullmatch(r"【[^【】]*】", title) or title in {
            record["input"].get("method_name"),
            record["input"].get("activity_name"),
        }:
            continue
        if bid not in used and re.search("限|每|次|無法|不可|僅", text):
            hints.append({"code": "restriction", "block_id": bid})
    if record.get("missing_information"):
        hints.append({"code": "uncertain"})
    if record.get("rejected_facts"):
        hints.append({"code": "citation", "count": len(record["rejected_facts"])})
    labels = {
        "number": "數字不在原文",
        "weekday": "星期不在原文",
        "reward": "獎勵名稱不在原文",
        "restriction": "可能漏掉限制",
        "uncertain": "模型標示待確認",
        "citation": "引用無效",
    }
    return [{**hint, "label": labels[hint["code"]]} for hint in hints]
