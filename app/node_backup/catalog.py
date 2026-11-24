"""Reconstruct version-one Node catalogs with their original activity/method IDs."""

import re

from app.node_backup.html import (
    DATE,
    ELIGIBILITY,
    as_sources,
    children,
    clean,
    comparable,
    digest,
    fingerprint,
    merge_manual,
    reconcile,
    review_blocks,
    unique,
)
from app.node_backup.primary import primary_catalog
from app.periods import PHASE

LABELS = {
    "overview": "概要",
    "eligibility": "參加資格",
    "steps": "步驟",
    "reward": "獎勵",
    "condition": "取得條件",
    "rewardQuantity": "獎勵數量",
    "rewardChance": "取得性質／機率",
    "unit": "適用單位",
    "payment": "付費條件",
    "limits": "限制",
    "costs": "費用",
    "participation": "參加期間",
    "claim": "領獎期間",
    "opening": "開領時間",
    "effect": "效果到期",
    "uncertain": "待確認",
}
DATE_LABELS = {
    "participation": "活動日期",
    "claim": "領獎期間",
    "opening": "開領",
    "effect": "效果到期",
}


def event_title(soup):
    node = soup.select_one(".content h1, .bulletin_main h1, .box > .title > h1")
    return clean(node.get_text()) if node else ""


def split_event(html, notice):
    soup, pairs = review_blocks(html)
    title = event_title(soup)
    containers = soup.select(".content, .bulletin_main")
    if not containers:
        return []
    container = containers[0]
    labels = [
        clean("".join(n.get_text() for n in children(div, {"h3"})))
        for div in children(container, {"div"})
    ]
    labels = [label for label in labels if label]
    aliases = {
        "星夜馬戲團in地球防衛總部": "星夜馬戲團",
        "挑戰者伺服器第二季": "挑戰者伺服器S2",
    }
    valid = (
        title
        and len(labels) >= 3
        and re.fullmatch("活動時間[：:]", labels[0])
        and comparable(labels[1])
        in {comparable(title), comparable(aliases.get(title, ""))}
        and labels[-1] == "注意事項"
        and all(v == "編輯紀錄" for v in labels[2:-1])
    )
    if not valid:
        return []
    shared, sections = [], [{"blocks": []}]
    divider = False
    for node, block in pairs:
        pane = node
        while pane.parent is not container and pane.parent is not None:
            pane = pane.parent
        label = clean("".join(n.get_text() for n in children(pane, {"h3"})))
        if node.name == "h3" or not label:
            continue
        if re.fullmatch("活動時間[：:]", label):
            if re.match(r"\d{4}/\d{1,2}/\d{1,2}", block["text"]):
                shared += as_sources([block], "版本共用期間")
            continue
        if label in {"注意事項", "編輯紀錄"}:
            shared += as_sources(
                [block], "共用注意事項" if label == "注意事項" else label
            )
            continue
        previous = next(
            (
                p
                for p in node.previous_siblings
                if getattr(p, "name", None) and (p.name == "hr" or clean(p.get_text()))
            ),
            None,
        )
        if previous is not None and previous.name == "hr":
            divider = True
        value = block["text"]
        bracketed = re.fullmatch(r"(?:【([^【】]+)】|〖([^〖〗]+)〗)", value)
        styles = [n.get("style", "") for n in [node, *node.select("[style]")]]
        bold = any(re.search(r"font-weight:\s*(?:700|bold)\b", s) for s in styles)
        large = any(re.search(r"font-size:\s*20pt\b", s) for s in styles)
        heading = (
            node.name in {"p", "h1", "h2", "h3", "h4", "h5", "h6"}
            and len(value) <= 80
            and "rows" not in block
            and (node.name.startswith("h") or bold and (bracketed or large and divider))
        )
        if heading:
            anchored = any(
                not n["id"].startswith("docs-internal-guid")
                for n in node.select("[id]")
            )
            sections.append(
                {
                    "title": next((s for s in bracketed.groups() if s), value)
                    if bracketed
                    else value,
                    "large": large,
                    "afterDivider": divider,
                    "anchoredBoundary": anchored and divider,
                    "blocks": [block],
                }
            )
            divider = False
        else:
            sections[-1]["blocks"].append(block)
            if value:
                divider = False
    if sum(s["scope"] == "版本共用期間" for s in shared) != 1:
        return []
    intro, *named = sections

    def find(section, pattern):
        return next((b for b in section["blocks"] if pattern.search(b["text"])), None)

    def date(section):
        return find(section, DATE)

    def qualification(section):
        return find(section, ELIGIBILITY)

    independent = [
        s
        for s in named
        if date(s)
        and (
            qualification(s)
            or re.fullmatch(r"活動(?:日期|時間)[：:]\s*永久[。.]?", date(s)["text"])
        )
    ]
    if not independent and not qualification(intro):
        return []
    page_conditions = [
        b
        for b in intro["blocks"]
        if DATE.search(b["text"]) or ELIGIBILITY.search(b["text"])
    ]
    activities = []
    if independent:
        current = group = peer = dated = None
        if date(intro):
            current = {"title": title, "local": page_conditions, "sections": []}
            activities.append(current)
        for index, section in enumerate(named):
            following = named[index + 1] if index + 1 < len(named) else None
            if section["large"]:
                dated = (
                    section["title"]
                    if not date(section)
                    and not qualification(section)
                    and following
                    and not following["large"]
                    and date(following)
                    else None
                )
                peer = None
            transfer = qualification(section) and any(
                re.search(r"最後可轉移時間為\d{4}年", b["text"])
                for b in section["blocks"]
            )
            if (
                section in independent
                or dated
                and not section["large"]
                and date(section)
                or transfer
            ):
                group = None
                local = [
                    b
                    for b in section["blocks"]
                    if b is section["blocks"][0]
                    or b is date(section)
                    or b is qualification(section)
                    or PHASE.search(b["text"])
                ]
                body = [b for b in section["blocks"] if b not in local]
                current = {
                    "title": section["title"],
                    "local": local,
                    "groupTitle": dated,
                    "noSharedPeriod": bool(transfer),
                    "sections": [
                        {
                            "title": "參與方式",
                            "blocks": body,
                            "reviewBoundary": bool(transfer and not date(section)),
                        }
                    ]
                    if body
                    else [],
                }
                activities.append(current)
            elif dated and section["title"] == dated:
                shared += as_sources(section["blocks"], "活動分組")
            elif current:
                if title == "維多利亞盃" and section["title"] in {
                    "運動會小遊戲",
                    "運動會狩獵支援",
                    "運動會拳擊機",
                }:
                    peer = {
                        "title": section["title"],
                        "local": section["blocks"],
                        "sections": [],
                        "noSharedPeriod": True,
                        "legacyTitle": current["title"],
                    }
                    activities.append(peer)
                    continue
                if peer:
                    peer["sections"].append(section)
                    continue
                if section["large"]:
                    group = (
                        section["title"]
                        if section["afterDivider"]
                        and qualification(section)
                        and following
                        and not following["large"]
                        and following not in independent
                        else None
                    )
                current["sections"].append(
                    {
                        **section,
                        "group": group,
                        "keepMethodId": True,
                        **(
                            {"groupOverview": True, "reviewBoundary": True}
                            if group == section["title"]
                            else {}
                        ),
                    }
                    if group
                    else section
                )
            else:
                shared += as_sources(section["blocks"], "活動歸屬待確認")
        shared += as_sources(intro["blocks"], "版本共用條件與說明")
    else:
        content = [b for b in intro["blocks"] if b not in page_conditions]
        activity = {"title": title, "local": page_conditions.copy(), "sections": []}
        activities.append(activity)
        has_groups = any(
            s["large"]
            and index + 1 < len(named)
            and not named[index + 1]["large"]
            and not named[index + 1]["anchoredBoundary"]
            for index, s in enumerate(named)
        )
        overview = [b for b in content if b["text"]]
        if overview:
            reference = bool(named) and not any(
                re.search(r"獲得.*獎勵|[擲投]骰", b["text"]) for b in overview
            )
            activity["sections"].append(
                {
                    "title": "活動說明" if reference else "參與方式",
                    "blocks": content,
                    "reference": reference,
                }
            )
        else:
            activity["local"] += content
        group = None
        for index, section in enumerate(named):
            if has_groups and (section["large"] or section["anchoredBoundary"]):
                group = section["title"]
                if (
                    index + 1 < len(named)
                    and not named[index + 1]["large"]
                    and not named[index + 1]["anchoredBoundary"]
                ):
                    if len(section["blocks"]) > 1:
                        activity["sections"].append(
                            {
                                **section,
                                "group": group,
                                "groupOverview": True,
                                "reference": True,
                            }
                        )
                    continue
                activity["sections"].append(section)
            else:
                activity["sections"].append(
                    {**section, "group": None if section["afterDivider"] else group}
                )
    result, seen = [], set()
    for activity in activities:
        activity_id = "beanfun-event-" + digest(
            notice["url"] + "\n" + activity["title"]
        )
        if activity_id in seen:
            continue
        seen.add(activity_id)
        sections = activity["sections"]
        if (
            len(sections) == 2
            and sections[0]["title"] == "遊戲說明"
            and sections[1]["title"] == "活動獎勵"
            and any(
                re.search("根據遊戲結果獲得.*分數", b["text"])
                for b in sections[1]["blocks"]
            )
            and any("rows" in b for b in sections[1]["blocks"])
        ):
            sections = [
                {
                    **sections[0],
                    "title": "遊戲玩法與獎勵",
                    "blocks": sections[0]["blocks"] + sections[1]["blocks"],
                }
            ]
        conditions = shared + as_sources(activity["local"], "活動共用條件與說明")
        sources, methods, method_seen = conditions.copy(), [], set()
        groups = {s.get("group"): s for s in sections if s.get("groupOverview")}
        for section in sections or [{"title": "參與方式", "blocks": []}]:
            group = section.get("group")
            method_id = (
                activity_id
                + "-method-"
                + digest(
                    ("" if section.get("keepMethodId") else group or "")
                    + "\n"
                    + section["title"]
                )
            )
            if method_id in method_seen:
                sources += as_sources(section["blocks"], "活動歸屬待確認")
                continue
            method_seen.add(method_id)
            scoped = as_sources(
                section["blocks"],
                group + " › " + section["title"] if group else section["title"],
            )
            sources += scoped
            separate_shop = "商店" in section["title"] and any(
                re.search("版本更新後.*新增", b["text"]) for b in scoped
            )
            group_blocks = groups.get(group, {}).get("blocks", [])
            group_eligibility = next(
                (b for b in group_blocks if ELIGIBILITY.search(b["text"])), None
            )
            applicable = [
                b
                for b in conditions
                if not group_eligibility
                or b["scope"] != "活動共用條件與說明"
                or not (
                    ELIGIBILITY.search(b["text"])
                    or DATE.search(b["text"])
                    or PHASE.search(b["text"])
                )
            ]
            date_title = (
                "楓之谷競速"
                if title == "楓之谷學院" and section["title"] == "維多利亞船艇競賽"
                else section["title"]
            )
            group_date = next(
                (
                    b
                    for b in group_blocks
                    if b["text"].startswith("└")
                    and date_title + "：" in b["text"]
                    and re.search(r"\d+/\d+.*[~～]", b["text"])
                ),
                None,
            )
            legacy_title = activity.get("legacyTitle")
            methods.append(
                {
                    "id": method_id,
                    "title": section["title"],
                    "groupTitle": group,
                    "kind": "reference"
                    if section.get("reference")
                    or separate_shop
                    or section["title"].startswith("關於")
                    else "method",
                    "sourceIds": [b["id"] for b in scoped],
                    "sharedSourceIds": []
                    if separate_shop
                    else unique(
                        b["id"]
                        for b in applicable
                        + [
                            b
                            for b in group_blocks
                            if not b["text"].startswith("└")
                            or not re.search(r"\d+/\d+.*[~～]", b["text"])
                            or b is group_date
                        ]
                    ),
                    "dateSourceId": group_date["id"] if group_date else None,
                    "inheritParticipation": not separate_shop and not group_eligibility,
                    "legacyId": "beanfun-event-"
                    + digest(notice["url"] + "\n" + legacy_title)
                    + "-method-"
                    + digest("\n" + section["title"])
                    if legacy_title
                    else None,
                    "images": unique(url for b in scoped for url in b["images"]),
                }
            )
        result.append(
            {
                "id": activity_id,
                "title": activity["title"],
                "pageTitle": title,
                "officialUrl": notice["url"],
                "template": "beanfun-event-layout-v1",
                "groupTitle": activity.get("groupTitle"),
                "noSharedPeriod": activity.get("noSharedPeriod", False),
                "legacyActivityId": "beanfun-event-"
                + digest(notice["url"] + "\n" + activity["legacyTitle"])
                if activity.get("legacyTitle")
                else None,
                "sources": sorted(sources, key=lambda b: int(b["id"][1:])),
                "methods": methods,
                "local": [b for b in conditions if b["scope"] == "活動共用條件與說明"],
                "date": date({"blocks": activity["local"]}),
                "images": unique(url for b in sources for url in b["images"]),
                "sharedImages": unique(
                    url for b in activity["local"] for url in b["images"]
                ),
            }
        )
    return result


def analyzed_items(entry):
    published = entry.get("published")
    if not published:
        return None
    items = []
    for note in published["notes"]:
        activity_id = "agent-" + fingerprint([entry["url"], note["title"]])[:24]
        sources, methods = [], []
        for method in note["methods"]:
            method_id = activity_id + "-" + fingerprint(method["title"])[:14]
            ids = []
            for index, fact in enumerate(method["facts"]):
                source_id = method_id + "-" + str(index)
                kind, value = fact["kind"], fact["text"]
                if kind in DATE_LABELS:
                    value = DATE_LABELS[kind] + "：" + value
                elif kind == "reward":
                    value = (
                        "可獲得"
                        + ("椅子" if fact.get("rewardCategory") == "椅子" else "")
                        + "「"
                        + value
                        + "」"
                    )
                sources.append(
                    {
                        "id": source_id,
                        "text": value,
                        "scope": "公告整理 · " + LABELS[kind],
                        "images": [],
                        "original_id": fact["source"],
                    }
                )
                ids.append(source_id)
            methods.append(
                {
                    "id": method_id,
                    "title": method["title"],
                    "kind": "method",
                    "sourceIds": ids,
                    "sharedSourceIds": [],
                    "images": [],
                    "original_method": method,
                }
            )
        items.append(
            {
                "id": activity_id,
                "title": note["title"],
                "pageTitle": entry["title"],
                "officialUrl": entry["url"],
                "discoverySnapshot": published["snapshot"],
                "template": "agent-v1",
                "sources": sources,
                "methods": methods,
                "local": [],
                "images": [],
                "sharedImages": [],
                "original_note": note,
            }
        )
    return items


def load_catalog(backup):
    registry = backup.json("discovery.json", {"entries": {}})
    analysis = backup.json("notice-analysis.json", {})
    source = backup.json("activity-source.json") or backup.json("summary.json")
    primary = []
    if source:
        primary = primary_catalog(backup.text(source["snapshot"]))
        for item in primary:
            item["local"] = [
                s for s in item["sources"] if s.get("scope") == "活動共用條件與說明"
            ]
            item["date"] = next(
                (s for s in item["local"] if DATE.search(s["text"])), None
            )
            item["discoverySnapshot"] = source["snapshot"]
    extra = []
    for original in registry["entries"].values():
        if original["kind"] != "version":
            continue
        entry = original.copy()
        published = (
            None
            if entry.get("existing")
            else analyzed_items(analysis.get(entry["id"], {}))
        )
        review = entry.get("review", {})
        if published is not None:
            extra += merge_manual(published, review.get("entries", []))
            continue
        fallback = analysis.get(entry["id"], {}).get("fallbackSnapshot")
        if fallback:
            entry["snapshot"] = fallback
        if (
            entry.get("existing")
            or review
            and review.get("snapshot") != entry["snapshot"]
        ):
            items = merge_manual([], review.get("entries", []))
        else:
            items = reconcile(
                split_event(backup.text(entry["snapshot"]), entry),
                review.get("entries", [])
                if review.get("snapshot") == entry["snapshot"]
                else [],
            )
        for item in items:
            item["discoverySnapshot"] = review.get("snapshot", entry["snapshot"])
        extra += items
    manual = backup.json("manual-split.json", {})
    confirmed = (
        manual.get("entries", [])
        if source
        and manual.get("fingerprint") == digest(backup.text(source["snapshot"]))
        else []
    )
    return merge_manual(primary, confirmed) + extra
