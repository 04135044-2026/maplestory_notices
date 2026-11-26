"""Pure Node-compatible manual review document and method construction."""

import re
from copy import deepcopy

from app.node_backup.html import OFFICIAL, digest, fingerprint, review_blocks, unique
from app.node_backup.primary import primary_catalog


class SplitError(ValueError):
    def __init__(self, message, status=422):
        super().__init__(message)
        self.status = status


def review_document(html):
    return {
        "fingerprint": digest(html),
        "blocks": [block for _, block in review_blocks(html)[1]],
    }


def editor_methods(notice, html, items, *, stale=False):
    """Map editor selections by node identity without changing catalog sources."""
    soup, blocks = review_blocks(html)
    available = {block["id"] for _, block in blocks}
    mapping = {}
    if (
        notice["url"] == OFFICIAL
        and not stale
        and any(
            bid.startswith("P")
            for a in items
            for child in a["methods"]
            for bid in child["sourceIds"] + child.get("sharedSourceIds", [])
        )
    ):
        source_nodes = {}
        primary_catalog(html, soup=soup, source_nodes=source_nodes)
        by_node = {id(node): block["id"] for node, block in blocks}
        mapping = {
            pid: by_node[id(node)]
            for pid, node in source_nodes.items()
            if id(node) in by_node
        }
    result = []

    def mapped(ids, sources):
        selected, missing = [], []
        for source_id in ids:
            bid = mapping.get(source_id, source_id)
            if bid in available:
                selected.append(bid)
            else:
                missing.append(sources.get(source_id, source_id))
        return unique(selected), unique(missing)

    for item in items:
        sources = {s["id"]: s["text"] for s in item["sources"]}
        for method in item["methods"]:
            own, missing_own = mapped(method["sourceIds"] if not stale else [], sources)
            shared, missing_shared = mapped(
                method.get("sharedSourceIds", []) if not stale else [], sources
            )
            result.append(
                {
                    "id": method["id"],
                    "parent": item["id"],
                    "title": method["title"],
                    "own": own,
                    "shared": [bid for bid in shared if bid not in own],
                    "unmapped": unique(missing_own + missing_shared),
                }
            )
    return result


def manual_activity(document, form, automatic, notice):
    def value(name):
        return form.get(name, [""])[0].strip()

    if form.get("fingerprint", [""])[0] != document["fingerprint"]:
        raise SplitError("來源已更新，請重新核對人工歸屬。", 409)
    title, method = value("title"), value("method")
    own, shared = unique(form.get("own", [])), unique(form.get("shared", []))
    available = {b["id"] for b in document["blocks"]}
    if not method:
        raise SplitError("方法名稱未填。")
    if (
        len(title.encode("utf-16-le")) // 2 > 100
        or len(method.encode("utf-16-le")) // 2 > 100
    ):
        raise SplitError("活動或方法名稱超過 100 字。")
    if not own:
        raise SplitError("未勾選任何方法內容。")
    if set(own) & set(shared):
        raise SplitError("同一區塊不可同時勾選為方法內容與共用條件。")
    if not set(own + shared) <= available:
        raise SplitError("勾選的區塊不在這份公告。")
    target, parent_id = form.get("target", [""])[0], form.get("parent", [""])[0]
    current = next(
        (a for a in automatic if any(m["id"] == target for m in a["methods"])),
        None,
    )
    parent = (
        next((a for a in automatic if a["id"] == parent_id), None)
        if parent_id
        else current
    )
    if target and current is None or parent_id and parent is None:
        raise SplitError("選取的活動或方法已不在這份來源。")
    if parent is None and not title:
        raise SplitError("新增活動時請填寫活動名稱。")
    aid = (
        parent["id"] if parent else "manual-" + fingerprint([notice["id"], title])[:20]
    )
    mid = target or aid + "-method-" + fingerprint([method])[:20]
    sources = [
        {
            **deepcopy(b),
            "scope": "人工確認共用條件" if b["id"] in shared else "人工確認取得方法",
        }
        for b in document["blocks"]
        if b["id"] in own or b["id"] in shared
    ]
    images = [url for b in sources for url in b["images"]]
    result = {
        "id": aid,
        "title": parent["title"] if parent else title,
        "pageTitle": notice.get("title") or "公告 19129",
        "officialUrl": notice["url"],
        "sources": sources,
        "images": images,
        "local": [b for b in sources if b["id"] in shared],
        "dates": None,
        "template": "manual-v1",
        "methods": [
            {
                "id": mid,
                "title": method,
                "kind": "method",
                "images": images,
                "sourceIds": own,
                "sharedSourceIds": shared,
            }
        ],
        "sharedImages": [
            url for b in sources if b["id"] in shared for url in b["images"]
        ],
    }
    if current:
        result["fromActivityId"] = current["id"]
    eligibility = next(
        (b for b in sources if re.match(r"^(參加條件|活動資格)[：:]", b["text"])),
        None,
    )
    if eligibility:
        result["eligibility"] = eligibility
    return result
