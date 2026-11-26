"""The historical 19129 hierarchy template and its stable P-source identities."""

import re
from copy import deepcopy

from app.node_backup.html import (
    DATE,
    ELIGIBILITY,
    OFFICIAL,
    children,
    clean,
    digest,
    images,
    soup_document,
    table_cells,
    table_rows,
    unique,
)


def node_text(node):
    if node.name == "table":
        return "\n".join(" | ".join(row) for row in table_rows(node))
    if node.name in {"ul", "ol"}:
        return "\n".join(clean(li.get_text()) for li in children(node, {"li"}))
    copy = deepcopy(node)
    for br in copy.find_all("br"):
        br.replace_with("\n")
    return clean(copy.get_text())


def primary_catalog(html, *, soup=None, source_nodes=None):
    soup = soup if soup is not None else soup_document(html)
    content = soup.select_one(".content, .bulletin_main")
    if content is None:
        raise ValueError("Primary HTML has no supported content container")
    title_node = next(iter(children(content, {"h1"})), None) or soup.select_one(
        ".box > .title > h1"
    )
    page_title = clean(title_node.get_text()) if title_node else ""
    panes = {}
    for pane in children(content, {"div"}):
        label = clean("".join(h.get_text() for h in children(pane, {"h3"})))
        panes[label] = pane
    if not all(k in panes for k in [page_title, "活動時間：", "注意事項"]):
        raise ValueError("Primary HTML template has changed")
    body = panes[page_title]
    spans = children(body, {"span"})
    if len(spans) == 1:
        body = spans[0]
    nodes = children(body)
    headers = []
    for index, node in enumerate(nodes):
        value = clean(node.get_text())
        if not re.fullmatch("【[^【】]+】", value):
            continue
        styles = ";".join(n.get("style", "") for n in [node, *node.select("[style]")])
        size = re.search(r"font-size:\s*(20|15)pt\b", styles)
        if (
            node.name != "p"
            or size is None
            or not re.search(r"font-weight:\s*700\b", styles)
        ):
            raise ValueError("Unsupported primary heading style")
        headers.append({"title": value[1:-1], "size": int(size[1]), "index": index})
    if not headers:
        raise ValueError("Primary HTML has no supported activity headings")
    ordinal = 0

    def paragraphs(selected, scope):
        nonlocal ordinal
        result, leading = [], []
        for node in selected:
            if node.name not in {"p", "table", "ul", "ol", "li"}:
                continue
            value, urls = node_text(node), images(node)
            if value:
                ordinal += 1
                block = {
                    "id": f"P{ordinal:03}",
                    "scope": scope,
                    "text": value,
                    "images": urls,
                    "beforeImages": leading,
                }
                if source_nodes is not None:
                    source_nodes[block["id"]] = node
                if node.name == "table":
                    block.update(rows=table_rows(node), cells=table_cells(node))
                result.append(block)
                leading = []
            elif urls and result:
                result[-1]["images"] += urls
            else:
                leading += urls
        return result

    intro = nodes[: headers[0]["index"]]
    shared = paragraphs(
        children(panes["活動時間："], {"p"}), "版本共用期間；各活動明示期間優先"
    )
    shared += paragraphs(intro, "版本共用條件與說明")
    shared += paragraphs(children(panes["注意事項"], {"p", "ul", "ol"}), "共用注意事項")
    sections = []
    for index, header in enumerate(headers):
        selected = nodes[
            header["index"] + 1 : headers[index + 1]["index"]
            if index + 1 < len(headers)
            else len(nodes)
        ]
        texts = [
            node_text(n)
            for n in selected
            if n.name in {"p", "table", "ul", "ol"} and node_text(n)
        ]
        sections.append(
            {
                **header,
                "nodes": selected,
                "texts": texts,
                "date": any(DATE.search(t) for t in texts),
                "qualification": any(ELIGIBILITY.search(t) for t in texts),
                "images": unique(u for n in selected for u in images(n)),
            }
        )
    groups, current, group_title, group_images = [], None, None, []
    for index, section in enumerate(sections):
        if section["date"] and section["qualification"]:
            current = {
                "section": section,
                "sections": [],
                "groupTitle": group_title,
                "groupImages": group_images,
            }
            groups.append(current)
        elif (
            section["size"] == 20
            and not section["texts"]
            and index + 1 < len(sections)
            and sections[index + 1]["date"]
        ):
            group_title, group_images, current = (
                section["title"],
                section["images"],
                None,
            )
        elif current is not None:
            current["sections"].append(
                {**section, "kind": "reference" if section["size"] == 20 else "method"}
            )
        else:
            raise ValueError("Unowned primary section")
    result = []
    for group in groups:
        section = group["section"]
        anchor = "\n".join(sorted(section["images"])) or "\n".join(
            sorted(section["texts"])
        )
        aid = "beanfun-19129-" + digest(anchor)
        local = paragraphs(section["nodes"], "活動共用條件與說明")
        methods = []
        for sub in group["sections"]:
            identity = (
                "images:" + digest("\n".join(sorted(sub["images"])))
                if sub["images"]
                else "text:" + digest("\n".join(sub["texts"]))
                if sub["texts"]
                else sub["title"]
            )
            scoped = paragraphs(
                sub["nodes"],
                ("補充說明：" if sub["kind"] == "reference" else "取得方法：")
                + sub["title"],
            )
            methods.append(
                {
                    "id": aid + "-method-" + digest(identity),
                    "title": sub["title"],
                    "kind": sub["kind"],
                    "images": sub["images"],
                    "_sources": scoped,
                }
            )
        if not any(m["kind"] == "method" for m in methods):
            methods.insert(
                0,
                {
                    "id": aid + "-method-participate",
                    "title": "參與方式",
                    "kind": "method",
                    "images": section["images"],
                    "_sources": [],
                },
            )
        sources = shared + local + [s for m in methods for s in m["_sources"]]
        rank = [
            s
            for s in sources
            if re.search(
                r"^設計師等級\s*\|\s*設計師優惠\s*\|\s*階級開放日期(?:\n|$)|每累積\d+個升級任務圖章.*提升設計師等級|提升設計師等級.*UI領取設計師的特別優惠",
                s["text"],
            )
        ]
        for source in rank:
            source["scope"] = "活動共用階級與開放日期（保留原表格位置）"
        reference = [
            s for m in methods if m["kind"] == "reference" for s in m["_sources"]
        ]
        shared_ids = unique(s["id"] for s in shared + local + rank + reference)
        for method in methods:
            method["sourceIds"] = [s["id"] for s in method.pop("_sources")]
            method["sharedSourceIds"] = shared_ids
        result.append(
            {
                "id": aid,
                "title": section["title"],
                "pageTitle": page_title,
                "url": OFFICIAL,
                "template": "beanfun-eventad-19129-hierarchy-v1",
                "groupTitle": group["groupTitle"],
                "sources": sources,
                "methods": methods,
                "local": local,
                "date": next((s for s in local if DATE.search(s["text"])), None),
                "sharedImages": unique(
                    [u for n in intro for u in images(n)]
                    + group["groupImages"]
                    + section["images"]
                    + [
                        u
                        for m in methods
                        if m["kind"] == "reference"
                        for u in m["images"]
                    ]
                ),
                "images": unique(
                    u for n in [section, *group["sections"]] for u in n["images"]
                ),
            }
        )
    return result
