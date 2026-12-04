"""Versioned, pure announcement splitting; legacy rules remain immutable."""

import re
from copy import deepcopy
from urllib.parse import urlsplit

from app.node_backup.catalog import event_title, split_event
from app.node_backup.html import (
    DATE,
    ELIGIBILITY,
    OFFICIAL,
    clean,
    comparable,
    digest,
    review_blocks,
    unique,
)
from app.node_backup.primary import primary_catalog


def split_notice(
    notice, html, version="node", *, has_agents=False, allow_bulletin=True
):
    if has_agents:
        return []
    if version == "node":
        if notice["url"] == OFFICIAL:
            items = primary_catalog(html)
            for item in items:
                item["local"] = [
                    s for s in item["sources"] if s.get("scope") == "活動共用條件與說明"
                ]
                item["date"] = next(
                    (s for s in item["local"] if DATE.search(s["text"])), None
                )
            return items
        if notice["kind"] == "version" and (
            allow_bulletin
            or urlsplit(notice["url"]).hostname != "maplestory.beanfun.com"
        ):
            return split_event(html, notice)
        return []
    if version not in {"v1", "v2"}:
        raise ValueError("Unsupported split rule version")
    if (
        notice["kind"] != "version"
        or urlsplit(notice["url"]).hostname == "maplestory.beanfun.com"
    ):
        return []
    items = split_initial(notice, html, horizontal=version == "v2")
    if version == "v2":
        from app.period_reference import reference_date

        reference = reference_date(html, notice.get("published_date"))
        for item in items:
            item["period_rule"] = "v2"
            item["period_reference"] = reference
    return items


def heading(node, block):
    value = block["text"]
    if "rows" in block or not value or len(value) > 100:
        return None
    bracket = re.fullmatch(r"[【〖]([^【】〖〗]+)[】〗](?:[：:].*)?", value)
    styles = ";".join(n.get("style", "") for n in [node, *node.select("[style]")])
    sizes = [float(n) for n in re.findall(r"font-size:\s*([\d.]+)pt", styles)]
    large = max(sizes, default=0) >= 20
    bold = bool(re.search(r"font-weight:\s*(?:700|bold)\b", styles))
    if not (bracket or node.name in {"h2", "h3", "h4", "h5", "h6"} or large and bold):
        return None
    title = bracket[1] if bracket else value
    # Picture-viewing instructions are display hints rather than activity names.
    title = re.sub(r"[（(]右鍵點擊.*$", "", title).strip()
    return {
        "title": title,
        "major": large or node.name in {"h2", "h3"},
        "blocks": [block],
    }


def normalize_roles(items, owners):
    """Each own block has one section owner; universal own blocks become shared."""
    for item in items:
        methods = item["methods"]
        all_own = (
            set.intersection(*(set(m["sourceIds"]) for m in methods))
            if len(methods) > 1
            else set()
        )
        for method in methods:
            method["sourceIds"] = unique(
                bid
                for bid in method["sourceIds"]
                if bid not in all_own and owners[bid] == (item["id"], method["id"])
            )
            method["sharedSourceIds"] = unique(
                bid
                for bid in method.get("sharedSourceIds", [])
                + sorted(all_own, key=lambda b: int(b[1:]))
                if bid not in method["sourceIds"]
            )
    return items


SECTION_DATE = re.compile(r"^活動(?:日期|時間|期間)")


def section_has_date(part):
    return any(SECTION_DATE.search(b["text"]) for b in part["blocks"])


def horizontal_groups(sections, title):
    """Use separators as boundaries while preserving the initial heading test."""
    if not any(section_has_date(part) for part in sections):
        return [{"title": title, "parts": list(sections)}]
    groups, current, segment = [], None, None
    for part in sections:
        independent = any(DATE.search(b["text"]) for b in part["blocks"]) and any(
            ELIGIBILITY.search(b["text"]) for b in part["blocks"]
        )
        boundary = part["segment"] != segment
        dated_child = (
            current is not None
            and not boundary
            and not section_has_date(current["parts"][0])
            and section_has_date(part)
        )
        if (
            current is None
            or boundary
            and (part["major"] or independent)
            or dated_child
        ):
            current = {
                "title": part["title"]
                if part["major"] or independent or dated_child
                else title,
                "parts": [],
            }
            groups.append(current)
        current["parts"].append(part)
        segment = part["segment"]
    return groups


def group_has_content(group):
    return any(
        b["images"] or b["id"] != part.get("heading_id") and b["text"].strip()
        for part in group["parts"]
        for b in part["blocks"]
    )


def split_initial(notice, html, *, horizontal=False):
    soup, pairs = review_blocks(html)
    root = soup.select_one(".content, .bulletin_main")
    if root is None:
        return []
    horizontal = horizontal and root.find("hr") is not None
    segments, number = {}, 0
    if horizontal:
        for node in root.descendants:
            if getattr(node, "name", None) == "hr":
                number += 1
            segments[id(node)] = number
    title = event_title(soup) or clean(notice["title"]).strip("【】")
    shared, intro, sections = [], [], []
    section = None
    for node, block in pairs:
        pane = node
        while pane.parent is not root and pane.parent is not None:
            pane = pane.parent
        label_node = pane.find("h3", recursive=False) if pane is not root else None
        label = clean(label_node.get_text()) if label_node else ""
        if re.fullmatch(r"活動(?:時間|期間)[：:]?", label) or label in {
            "注意事項",
            "編輯紀錄",
        }:
            if node is not label_node:
                shared.append(
                    {
                        **block,
                        "scope": "版本共用期間" if label.startswith("活動") else label,
                    }
                )
            continue
        if node is label_node or node.name == "h1":
            continue
        found = heading(node, block)
        if found:
            if horizontal:
                found.update(segment=segments[id(node)], heading_id=block["id"])
            sections.append(found)
            section = found
        elif section is None:
            intro.append(block)
        else:
            section["blocks"].append(block)
    if not sections and not intro:
        return []
    named_sections = bool(sections)
    intro_conditions, intro_content = [], []
    for block in intro:
        if DATE.search(block["text"]) or ELIGIBILITY.search(block["text"]):
            intro_conditions.append(block)
        elif block["text"].strip() or block["images"]:
            intro_content.append(block)
    shared += [{**b, "scope": "版本共用條件與說明"} for b in intro_conditions]
    if not named_sections and intro_content:
        sections = [{"title": title, "major": True, "blocks": intro_content}]
        if horizontal:
            sections[0]["segment"] = 0
    # Standalone notes in general server settings apply across the announcement;
    # named tasks, reward tables and their own caveats retain section ownership.
    for part in sections:
        if named_sections and re.search("基本設定|一般說明|共通規則", part["title"]):
            general = [b for b in part["blocks"] if b["text"].startswith("※")]
            ids = {b["id"] for b in general}
            shared += [{**b, "scope": "版本共用條件與說明"} for b in general]
            part["blocks"] = [b for b in part["blocks"] if b["id"] not in ids]
    groups, current = [], None
    for part in [] if horizontal else sections:
        independent = any(DATE.search(b["text"]) for b in part["blocks"]) and any(
            ELIGIBILITY.search(b["text"]) for b in part["blocks"]
        )
        if part["major"] or independent or current is None:
            current = {
                "title": part["title"] if part["major"] or independent else title,
                "parts": [],
            }
            groups.append(current)
        current["parts"].append(part)
    if horizontal:
        groups = horizontal_groups(sections, title)
    # Add the main method after grouping so named activity IDs and boundaries
    # remain unchanged. Empty introductions never create an empty method.
    if named_sections and intro_content:
        main = {"title": title, "blocks": intro_content}
        if comparable(groups[0]["title"]).casefold() == comparable(title).casefold():
            groups[0]["parts"].insert(0, main)
        else:
            groups.insert(0, {"title": title, "parts": [main]})
    if horizontal:
        groups = [group for group in groups if group_has_content(group)]
    result, owners = [], {}
    for group in groups:
        aid = "beanfun-event-" + digest(notice["url"] + "\n" + group["title"])
        sources, methods = {b["id"]: deepcopy(b) for b in shared}, {}
        for part in group["parts"]:
            own = part["blocks"]
            if not own:
                continue
            mid = aid + "-method-" + digest("\n" + part["title"])
            owners.update({b["id"]: (aid, mid) for b in own})
            scoped = [{**b, "scope": "取得方法：" + part["title"]} for b in own]
            sources.update({b["id"]: b for b in scoped})
            if mid in methods:
                methods[mid]["sourceIds"] += [b["id"] for b in own]
                methods[mid]["images"] = unique(
                    methods[mid]["images"] + [u for b in own for u in b["images"]]
                )
                continue
            methods[mid] = {
                "id": mid,
                "title": part["title"],
                "kind": "method",
                "sourceIds": [b["id"] for b in own],
                "sharedSourceIds": [b["id"] for b in shared],
                "images": unique(u for b in own for u in b["images"]),
            }
            if horizontal:
                period = next(
                    (b for b in own if b["text"].startswith("活動期間")), None
                )
                if period:
                    methods[mid]["dateSourceId"] = period["id"]
        if not methods:
            continue
        blocks = list(sources.values())
        own_ids = {bid for method in methods.values() for bid in method["sourceIds"]}
        result.append(
            {
                "id": aid,
                "title": group["title"],
                "pageTitle": title,
                "officialUrl": notice["url"],
                "template": "rule-initial-v1",
                "sources": blocks,
                "methods": list(methods.values()),
                "local": [],
                "date": next(
                    (
                        b
                        for b in blocks
                        if b["id"] in own_ids and DATE.search(b["text"])
                    ),
                    next(
                        (b for b in intro_conditions if DATE.search(b["text"])),
                        next((b for b in shared if b["scope"] == "版本共用期間"), None),
                    ),
                ),
                "images": unique(u for b in blocks for u in b["images"]),
                "sharedImages": unique(u for b in shared for u in b["images"]),
            }
        )
    # Repeated titles combine their sections under the same stable activity ID.
    merged = {}
    for item in result:
        if item["id"] not in merged:
            merged[item["id"]] = item
        else:
            prior = merged[item["id"]]
            methods = {m["id"]: m for m in prior["methods"]}
            for method in item["methods"]:
                if method["id"] in methods:
                    old = methods[method["id"]]
                    for field in ("sourceIds", "sharedSourceIds", "images"):
                        old[field] = unique(old[field] + method[field])
                else:
                    methods[method["id"]] = method
            prior["methods"] = list(methods.values())
            prior["sources"] = list(
                {b["id"]: b for b in prior["sources"] + item["sources"]}.values()
            )
            prior["images"] = unique(prior["images"] + item["images"])
    return normalize_roles(list(merged.values()), owners)
