"""Display-note fallbacks for a new infographic draft."""

import json
import re

from app.key_terms import key_term_spans

EMPTY = {"", "未載明／待確認", "公告未載明"}
DATE_ONLY = re.compile(
    r"(?:\d+|[./:：年月日()（）~～－–—\s-]|(?:星期|週)?[一二三四五六天日]|"
    r"維護[前後]|維護結束後|至|到|上午|下午|凌晨|中午|晚上|時|分)+"
)


def facts(view, label):
    return [
        fact["text"].strip()
        for group in view["groups"]
        if group["label"] == label
        for fact in group["facts"]
        if fact["text"].strip() not in EMPTY
    ]


def page_condition(name, sentences):
    escaped = re.escape(name)
    patterns = (
        rf"(.+?)[：:]\s*{escaped}。?",
        rf"(.+?)[（(]對應{escaped}[）)]",
        rf"{escaped}[：:]\s*(.+)",
    )
    original = ""
    compact_name = compact(name)
    for sentence in sentences:
        if compact_name not in compact(sentence):
            continue
        original = original or sentence
        for pattern in patterns:
            match = re.fullmatch(pattern, sentence)
            if match and 0 < len(match[1].strip()) <= 24:
                return match[1].strip(), ""
    return "", original


def page_rewards(note):
    result = []
    seen = set()
    for method in note["methods"]:
        view = note["display"]["methods"][method["id"]]
        conditions = facts(view, "取得條件")
        quantities = facts(view, "獎勵數量")
        for name in dict.fromkeys(facts(view, "獎勵")):
            condition, original = page_condition(name, conditions)
            if (name, condition, original) in seen:
                continue
            seen.add((name, condition, original))
            quantity = next(
                (
                    m[1]
                    for text in quantities
                    if (m := re.fullmatch(rf"{re.escape(name)}[：:]\s*(\d+)個", text))
                ),
                None,
            )
            result.append(
                dict(
                    key=json.dumps(["fact", method["id"], name], ensure_ascii=False),
                    method=method["title"],
                    name=name,
                    condition=condition,
                    original=original,
                    quantity=quantity,
                    source=None,
                    table="",
                    header="",
                    group="",
                    paid="",
                    recipient="",
                )
            )
    return result


def default_rewards(choices):
    seen = set()
    ranked = []
    for index, row in enumerate(choices):
        if row["paid"]:
            continue
        ranked.append((not row["label"], row["name"] in seen, index))
        seen.add(row["name"])
    indices = sorted(index for _, _, index in sorted(ranked)[:5])
    return [choices[i] for i in indices]


def compact(text):
    return re.sub(r"\s", "", text).rstrip("。")


def qualifications(entries):
    distinct = {}
    for entry in entries:
        for line in re.split(r"[；\n]", entry):
            line = re.sub(
                r"^(?:活動資格|參加條件|參加資格)[：:為]\s*", "", line.strip()
            )
            match = re.fullmatch(
                r"(?:[^：「」]*：)?原文(?:資格：|列)「(.+?)」。?", line
            )
            text = (match[1] if match else line).rstrip("。")
            if text not in EMPTY:
                distinct.setdefault(compact(text), text)
    return [
        v
        for k, v in distinct.items()
        if not any(k != other and k in other for other in distinct)
    ]


def candidate_limits(entries, eligibility):
    rows = {}
    for line in entries:
        key = compact(line)
        if not key or re.search("營運政策|不可抗力|官方保留|營運方保留|逕行回收", line):
            continue
        if DATE_ONLY.fullmatch(key.strip("。；，,")) or any(
            key in compact(e) for e in eligibility
        ):
            continue
        rows.setdefault(key, line)
    return sorted(rows.values(), key=lambda text: not key_term_spans(text, "限制"))
