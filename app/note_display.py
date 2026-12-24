"""Pure HTML presentation of a note; the JSON facts remain unchanged."""

import re
import unicodedata
from functools import lru_cache

from app.date_groups import date_groups
from app.node_backup.html import review_blocks
from app.periods import period_text
from app.rule_splitting import heading
from app.summary_content import clause_kind

FACT_CATEGORIES = (
    ("參加資格",),
    ("參加期間", "領獎期間", "領獎期限", "開領時間", "效果到期"),
    ("步驟",),
    ("取得條件",),
    ("獎勵", "獎勵數量", "取得性質／機率", "機率"),
    ("限制",),
    ("費用", "成本", "付費條件"),
)
EMPTY_VALUES = {"", "公告未載明", "未載明／待確認"}


def ordered_originals(sources, source_order):
    """Deduplicate canonical block IDs, keeping their first catalog position."""
    order = {}
    for index, source_id in enumerate(source_order):
        order.setdefault(source_id, index)
    unique = {s["source_id"]: s for s in sources if s}
    return sorted(
        unique.values(),
        key=lambda s: (order.get(s["source_id"], len(source_order)), s["source_id"]),
    )


TABLE_KINDS = {"reward", "rewardQuantity", "rewardChance", "condition", "costs"}
NUMBERED = re.compile(r"^(?:[（(]\d+[)）]|\d+[.)、）])")


def reward_list(source):
    """List numbered rewards, retaining rowspan-owned continuation rewards."""
    rows = (
        source.get("structure", {}).get("cells")
        or source.get("structure", {}).get("rows")
        or []
    )
    if not rows or any(len(row) not in (2, 3) for row in rows):
        return None
    for row in rows:
        for index, cell in enumerate(row):
            if not isinstance(cell, dict):
                continue
            if cell.get("colspan") not in (None, "", 1, "1"):
                return None
            span = cell.get("rowspan")
            if span not in (None, "", 1, "1") and not (
                index == 0
                and len(row) == 3
                and str(cell.get("text", "")).strip().isdigit()
                and str(span).isdigit()
                and 1 < int(span) <= len(rows)
            ):
                return None
    values = [
        [cell.get("text", "") if isinstance(cell, dict) else cell for cell in row]
        for row in rows
    ]
    header = values[0] if not str(values[0][0]).strip().isdigit() else []
    body = values[1:] if header else values
    grouped = []
    for index, row in enumerate(body):
        if len(row) == 3 and str(row[0]).strip().isdigit():
            raw = rows[index + bool(header)][0]
            span = int(raw.get("rowspan") or 1) if isinstance(raw, dict) else 1
            grouped.append({"number": row[0], "items": [row[1:]], "span": span})
        elif len(row) == 2 and grouped:
            grouped[-1]["items"].append(row)
        else:
            return None
    return (
        {"header": header, "rows": grouped}
        if grouped and all(len(row["items"]) == row["span"] for row in grouped)
        else None
    )


def rule_eligibility(sources, prefix="活動資格", preferred_source_ids=()):
    """Keep the official line and immediately following numbered conditions."""
    lines = [
        (line.strip(), source)
        for source in sources
        for line in source["text"].splitlines()
        if line.strip()
    ]
    candidates = sorted(
        enumerate(lines),
        key=lambda item: item[1][1]["source_id"] not in preferred_source_ids,
    )
    for index, (line, source) in candidates:
        if re.match(rf"^{prefix}[：:]", line):
            selected = [line]
            covered = {source["source_id"]}
            if re.fullmatch(rf"{prefix}[：:]\s*", line):
                for following, following_source in lines[index + 1 :]:
                    if not NUMBERED.match(following):
                        break
                    selected.append(following)
                    covered.add(following_source["source_id"])
            return {
                "text": "\n".join(selected),
                "label": "參加資格",
                "evidence": source,
                "manual": False,
                "covered_source_ids": covered,
            }
    return None


@lru_cache(maxsize=128)
def heading_ids(html):
    return frozenset(
        block["id"] for node, block in review_blocks(html)[1] if heading(node, block)
    )


def table_projection(method, source_order):
    if not method.get("org_summary"):
        return set(), []
    sources = method.get("own_sources")
    if sources is None:
        sources = ordered_originals(
            [s for f in method["facts"] for s in f.get("evidences", [])], source_order
        )
    tables = [s for s in sources if s.get("kind") == "table"]
    table_ids = {s["source_id"] for s in tables}
    candidates = [
        f
        for f in method["facts"]
        if not f["manual"]
        and f.get("kind") not in {"limits", "eligibility", "payment", "uncertain"}
        and any(s["source_id"] in table_ids for s in f.get("evidences", []))
    ]
    hidden = {f["id"] for f in candidates}
    remaining = {
        s["source_id"]
        for f in method["facts"]
        if f.get("id") not in hidden
        for s in f.get("evidences", [f.get("evidence")])
        if s
    }
    entries, captions = [], set()
    for source in tables:
        index = sources.index(source)
        previous = sources[index - 1] if index else None
        caption = (
            previous
            if previous
            and previous.get("kind") in {"text", "paragraph"}
            and previous["text"].strip()
            and not previous.get("heading")
            and not previous.get("images")
            else None
        )
        if caption:
            captions.add(caption["source_id"])
        entries.append(
            {
                "source": source,
                "reward_list": reward_list(source),
                "caption": caption,
                "prose": [],
                "open": len(
                    source["structure"].get("cells")
                    or source["structure"].get("rows")
                    or []
                )
                <= 40,
            }
        )
    placed = set(captions) | remaining
    for entry in entries:
        tid = entry["source"]["source_id"]
        references = [
            s
            for f in candidates
            if any(s["source_id"] == tid for s in f["evidences"])
            for s in f["evidences"]
            if s.get("kind") != "table"
            and not s.get("heading")
            and s["source_id"] not in table_ids
        ]
        for source in ordered_originals(references, source_order):
            if source["source_id"] not in placed:
                entry["prose"].append(source)
                placed.add(source["source_id"])
    return hidden, entries


DETAIL_KINDS = {"condition", "rewardQuantity", "rewardChance", "costs", "payment"}
LABEL_WORDS = {"獎勵", "獎勵數量", "取得條件", "限制", "費用", "步驟", "怎麼做"}


def fact_evidences(fact):
    return [e for e in (fact.get("evidences") or [fact.get("evidence")]) if e]


def strip_sentence_decoration(text):
    text = text.lstrip()
    while text and (
        unicodedata.category(text[0]) in {"So", "Sk"}
        or 0x2500 <= ord(text[0]) <= 0x25FF
        or text[0] in "•\ufe0f\ufe0e\u200d"
    ):
        text = text[1:].lstrip()
    return text


def reward_sentence_groups(groups, source_order=()):
    """Project official sentences without mutating facts or hiding manual edits."""
    facts = [f for g in groups for f in g["facts"]]
    text_facts = [
        f
        for f in facts
        if not f.get("manual")
        and all(e.get("kind") in (None, "text", "paragraph") for e in fact_evidences(f))
    ]
    blocks = {}
    for f in text_facts:
        if f.get("kind") != "reward" or f["text"].strip() in LABEL_WORDS:
            continue
        for e in fact_evidences(f):
            if not e.get("source_id") or not e.get("text", "").strip():
                continue
            block = blocks.setdefault(e["source_id"], {"text": e["text"], "names": []})
            name = f["text"].strip()
            if name not in block["names"]:
                block["names"].append(name)
    counts = {}
    for block in blocks.values():
        for name in block["names"]:
            counts[name] = counts.get(name, 0) + 1
    exclusive = {
        e["source_id"]
        for f in text_facts
        if f.get("kind") in DETAIL_KINDS
        for e in fact_evidences(f)
        if len(fact_evidences(f)) == 1
    }
    for block in blocks.values():
        block["names"] = [
            n for n in block["names"] if counts[n] == 1 or n in block["text"]
        ]
    blocks = {sid: b for sid, b in blocks.items() if b["names"] or sid in exclusive}
    hidden = {
        id(f)
        for f in text_facts
        if (
            f.get("kind") in DETAIL_KINDS
            and fact_evidences(f)
            and all(e.get("source_id") in blocks for e in fact_evidences(f))
        )
        or (
            f.get("kind") == "reward"
            and any(
                f["text"].strip() in b["text"] or f["text"].strip() in b["names"]
                for b in blocks.values()
            )
        )
    }
    order = {sid: i for i, sid in enumerate(source_order)}
    sentences = [
        {
            "label": "獎勵",
            "text": strip_sentence_decoration(b["text"]),
            "reward_names": b["names"],
            "source_id": sid,
            "manual": False,
        }
        for sid, b in sorted(
            blocks.items(), key=lambda pair: order.get(pair[0], len(order))
        )
    ]
    result, seen = [], set()
    for group in groups:
        remaining = []
        for f in group["facts"]:
            if id(f) in hidden:
                continue
            if f.get("kind") == "reward" and not f.get("manual"):
                name = f["text"].strip()
                if name in LABEL_WORDS or name in seen:
                    continue
                seen.add(name)
            remaining.append(
                {**f, "reward_names": [f["text"].strip()]}
                if f.get("kind") == "reward" and not f.get("manual")
                else f
            )
        if group["label"] == "獎勵":
            remaining = sentences + remaining
        if remaining or group.get("periods") or group.get("table_reference"):
            result.append({**group, "facts": remaining})
    return result


def present_note(note, source_order, period_sources=None):
    """Group periods with facts; deduplicate only full text with shared evidence."""
    period_sources = period_sources or {}
    rows = []

    def add(label, value):
        if value and value["text"].strip() not in EMPTY_VALUES:
            rows.append({**value, "label": label})

    add("參加資格", note["eligibility"])
    shared = note["shared_eligibility"]
    if shared and (
        not note["eligibility"] or shared["text"] != note["eligibility"]["text"]
    ):
        add("版本共用資格", shared)
    for period in note["periods"]:
        add(period["label"], period)
    if note.get("announcement_period"):
        add("整篇公告的活動時間", {"text": period_text(note["announcement_period"])})
    for rule in note["makeup"]:
        add("補完規則", rule)

    rows = [
        r
        for r in rows
        if not (
            r["label"] == "整篇公告的活動時間"
            and any(
                p.get("kind") == "participation"
                and p["text"].strip() == r["text"].strip()
                for p in rows
            )
        )
    ]
    categories = {
        label: rank for rank, labels in enumerate(FACT_CATEGORIES) for label in labels
    }
    activity_periods = [r for r in rows if "kind" in r]
    views = {}
    for method in note["methods"]:
        comparison_periods = [
            (p, period_sources.get(scope, {}).get(p["kind"]))
            for scope, values in (
                ("activity", activity_periods),
                (method["id"], method["periods"]),
            )
            for p in values
        ]
        groups, missing, duplicates = {}, [], []
        hidden, tables = table_projection(method, source_order)
        dated = (
            date_groups(method.get("own_sources", []), method.get("participation", {}))
            if method.get("is_v2")
            else None
        )
        rule_sources = method.get("rule_sources", [])
        own = set(method.get("own_source_ids", []))
        eligibility = rule_eligibility(rule_sources, preferred_source_ids=own)
        condition = rule_eligibility(
            [s for s in rule_sources if s["source_id"] in own], prefix="參加條件"
        )
        if not eligibility and method.get("rule_sources"):
            value = note["eligibility"] or note["shared_eligibility"]
            eligibility = (
                {**value, "manual": False}
                if value and value["text"].startswith("活動資格")
                else None
            )
        qualifications = [v for v in (eligibility, condition) if v]
        manual_eligibility = any(
            f["manual"] and f["label"] == "參加資格" for f in method["facts"]
        )
        if qualifications and not manual_eligibility:
            groups["參加資格"] = {"periods": [], "facts": qualifications}
        for period in method["periods"]:
            if period["text"].strip() in EMPTY_VALUES:
                continue
            groups.setdefault(period["label"], {"periods": [], "facts": []})[
                "periods"
            ].append(period)
        for fact in method["facts"]:
            if not fact["text"].strip():
                continue
            if dated and not fact["manual"]:
                continue
            if fact.get("id") in hidden:
                continue
            if (
                qualifications
                and not fact["manual"]
                and fact.get("kind") == "eligibility"
            ):

                def normalize(text):
                    return re.sub(r"[\s。；;]", "", text)

                value = normalize(fact["text"])
                cited = {
                    s["source_id"]
                    for s in fact.get("evidences", [fact.get("evidence")])
                    if s
                }
                covered = set().union(
                    *(q.get("covered_source_ids", set()) for q in qualifications)
                )
                if (cited and cited <= covered) or (
                    value and any(value in normalize(q["text"]) for q in qualifications)
                ):
                    duplicates.append(fact)
                    continue
            if fact["label"] == "待確認":
                missing.append(fact)
            elif (
                not fact["manual"]
                and fact["text"].strip()
                and any(
                    source_id is not None
                    and source_id == (fact.get("evidence") or {}).get("source_id")
                    and fact["label"].strip() == period["label"].strip()
                    and fact["text"].strip() in period["text"].strip()
                    for period, source_id in comparison_periods
                )
            ):
                duplicates.append(fact)
            else:
                groups.setdefault(fact["label"], {"periods": [], "facts": []})[
                    "facts"
                ].append(fact)
        missing_text = method.get("missing_information", "")
        if (
            missing_text
            and not dated
            and not any(f["text"].strip() == missing_text.strip() for f in missing)
        ):
            missing.append({"text": missing_text, "label": "待確認", "manual": False})
        # Stable sorting keeps first-seen labels within each category; facts retain
        # their original relative order within a label, including unknown labels.
        labels = sorted(
            groups, key=lambda label: categories.get(label, len(FACT_CATEGORIES))
        )
        layout_order = {
            label: rank
            for rank, label in enumerate(
                (
                    "參加資格",
                    "參加期間",
                    "領獎期間",
                    "領獎期限",
                    "開領時間",
                    "限制",
                    "步驟",
                    "取得條件",
                    "獎勵",
                    "獎勵數量",
                    "取得性質／機率",
                    "機率",
                    "費用",
                    "成本",
                    "付費條件",
                    "效果到期",
                )
            )
        }
        layout_order.update(
            {label: 1 for label in ("參加期間", "領獎期間", "領獎期限", "開領時間")}
        )
        views[method["id"]] = {
            "wide": bool(dated)
            or any(
                len(
                    t["source"]["structure"].get("cells")
                    or t["source"]["structure"].get("rows")
                    or []
                )
                > 18
                for t in tables
            )
            or sum(len(f["text"]) for g in groups.values() for f in g["facts"]) > 350,
            "groups": [{"label": label, **groups[label]} for label in labels],
            "layout_groups": [
                {"label": "怎麼做" if label == "步驟" else label, **groups[label]}
                for label in sorted(
                    labels, key=lambda label: layout_order.get(label, 100)
                )
            ],
            "tables": [] if dated else tables,
            "dated": dated,
            "image_hint": method.get("has_images", False) and not method.get("is_v2"),
            "empty_message": (
                "官方公告沒有這個項目的其他說明。"
                if method.get("summary_status") == "no_text"
                and not method.get("has_images")
                else "活動摘要尚未完成"
                if method["summary_pending"]
                and not dated
                and method.get("summary_status") != "no_text"
                else ""
            ),
            "missing": missing,
            "duplicates": duplicates,
            "show_state": any(
                method[key] != note[key] for key in ("state", "expiring_soon")
            ),
            # A fact represented by a period row still contributes its evidence.
            "originals": ordered_originals(
                method.get("rule_sources", [])
                if dated
                else method["originals"]
                if method["summary_pending"]
                else [
                    s
                    for f in method["facts"]
                    for s in f.get("evidences", [f.get("evidence")])
                ],
                source_order,
            ),
        }
        if dated:
            views[method["id"]]["originals"].sort(
                key=lambda s: bool(clause_kind(s["text"]))
            )
    eligibility_texts = [
        "；".join(
            f["text"]
            for group in view["groups"]
            if group["label"] == "參加資格"
            for f in group["facts"]
        )
        for view in views.values()
    ]
    common_eligibility = (
        eligibility_texts[0]
        if eligibility_texts and len(set(eligibility_texts)) == 1
        else ""
    )
    header_qualifications = {
        r["text"].strip() for r in rows if r["label"] == "參加資格"
    }
    if common_eligibility and not header_qualifications:
        header_qualifications.update(
            f["text"].strip()
            for view in views.values()
            for group in view["groups"]
            if group["label"] == "參加資格"
            for f in group["facts"]
        )
    pending_short = None
    for view in views.values():
        view["layout_groups"] = reward_sentence_groups(
            view["layout_groups"], source_order
        )
        view["layout_groups"] = [
            {
                **g,
                "facts": [
                    f
                    for f in g["facts"]
                    if not (
                        g["label"] == "參加資格"
                        and f["text"].strip() in header_qualifications
                    )
                ],
            }
            for g in view["layout_groups"]
        ]
        view["layout_groups"] = [
            g
            for g in view["layout_groups"]
            if g["facts"] or g["periods"] or g.get("table_reference")
        ]
        view["compact"] = bool(view["groups"]) and not (
            view["layout_groups"]
            or view["tables"]
            or view["dated"]
            or view["missing"]
            or view["empty_message"]
            or view["image_hint"]
            or view["show_state"]
        )
        if view["compact"]:
            view["wide"] = True
        if view["wide"]:
            if pending_short is not None:
                pending_short["wide"] = True
                pending_short = None
        elif pending_short is None:
            pending_short = view
        else:
            pending_short = None
    if pending_short is not None:
        pending_short["wide"] = True
    return {
        "summary_rows": rows,
        "header_eligibility": common_eligibility
        if not any(r["label"] == "參加資格" for r in rows)
        else "",
        "summary_originals": ordered_originals(
            [r.get("evidence") for r in rows], source_order
        ),
        "methods": views,
    }


def activity_header_rows(display):
    """Project header-only line breaks without changing shared summary data."""
    rows = []
    originals = sorted(display.get("summary_rows", []), key=lambda r: "kind" not in r)
    if display.get("header_eligibility"):
        originals = [
            *originals,
            {"label": "參加資格", "text": display["header_eligibility"]},
        ]
    qualification = r"[^；\n：:]*資格[：:]"
    for row in originals:
        label, text = row["label"], row["text"]
        eligibility = label in {"參加資格", "版本共用資格"}
        if label == "參加資格":
            headings = list(re.finditer(r"(?:^|；|\n)(" + qualification + r")", text))
            if len(headings) == 1 and headings[0].start() == 0:
                prefix = headings[0].group(1)
                label, text = prefix[:-1], text[len(prefix) :].lstrip()
            text = re.sub(r"；(?=" + qualification + r")", "\n", text)
        elif "kind" in row:
            text = text.replace("；", "\n")
        if text.strip():
            rows.append({"label": label, "text": text, "eligibility": eligibility})
    return rows
