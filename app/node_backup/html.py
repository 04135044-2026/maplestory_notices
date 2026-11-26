"""Read saved HTML using the legacy block/identity rules, without Node or I/O."""

import hashlib
import json
import re
import unicodedata
from copy import deepcopy
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup, Comment, NavigableString, Tag

OFFICIAL = "https://beanfun-event.beanfun.com/EventAD_Mobile/EventAD?eventAdId=19129"
IMAGE_HOSTS = {
    "tw.hicdn.beanfun.com",
    "beanfun-event.beanfun.com",
    "maplestory-event.beanfun.com",
    "maplestory.beanfun.com",
}
DATE = re.compile(r"^活動(?:日期|時間)[：:]")
ELIGIBILITY = re.compile(r"^(?:活動資格|參加條件)[：:]")


def clean(value):
    return re.sub(r"\s+", " ", value).strip()


def fingerprint(value):
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()


def digest(value, length=20):
    return hashlib.sha256(value.encode()).hexdigest()[:length]


def unique(values):
    return list(dict.fromkeys(values))


def soup_document(html, original=False):
    soup = BeautifulSoup(html, "html5lib")
    selectors = "script,style,noscript,iframe"
    if original:
        selectors += ",object,embed,template,form,svg"
    for node in soup.select(selectors):
        node.decompose()
    return soup


def text(node):
    return node.get_text() if isinstance(node, Tag) else str(node)


def children(node, names=None):
    return [
        c
        for c in node.children
        if isinstance(c, Tag) and (names is None or c.name in names)
    ]


def images(node, base=OFFICIAL, review=False):
    nodes = ([node] if node.name == "img" else []) + node.find_all("img")
    result = []
    for img in nodes:
        value = img.get("src")
        if not value:
            continue
        url = urljoin(base, value)
        parsed = urlsplit(url)
        if parsed.scheme in {"https", "http"} and (
            not review or parsed.hostname == "tw.hicdn.beanfun.com"
        ):
            result.append(url)
    return unique(result)


def table_rows(node):
    return [
        [clean(cell.get_text()) for cell in children(row, {"td", "th"})]
        for row in node.find_all("tr")
    ]


def table_cells(node):
    def cell_text(cell):
        copy = deepcopy(cell)
        for br in copy.find_all("br"):
            br.replace_with("\n")
        return "\n".join(filter(None, map(clean, copy.get_text().split("\n"))))

    return [
        [
            {
                "text": cell_text(cell),
                "heading": cell.name == "th",
                "colspan": int(cell.get("colspan", 1)) or 1,
                "rowspan": int(cell.get("rowspan", 1)) or 1,
            }
            for cell in children(row, {"td", "th"})
        ]
        for row in node.find_all("tr")
    ]


def review_blocks(html, *, soup=None):
    soup = soup if soup is not None else soup_document(html)
    root = soup.select_one(".content, .bulletin_main") or soup.body
    result = []
    for node in root.select("h1,h2,h3,h4,h5,h6,p,table,ul,ol,img"):
        ancestors = []
        for parent in node.parents:
            if parent is root:
                break
            ancestors.append(parent.name)
        if set(ancestors) & {"table", "ul", "ol", "p"}:
            continue
        rows = table_rows(node) if node.name == "table" else None
        value = (
            "\n".join(" | ".join(row) for row in rows)
            if rows is not None
            else clean(node.get_text())
        )
        urls = images(node, review=True)
        if value or urls:
            block = {"id": f"B{len(result) + 1}", "text": value, "images": urls}
            if rows is not None:
                block.update(rows=rows, cells=table_cells(node))
            result.append((node, block))
    if not result and root.get_text().strip():
        result.append(
            (root, {"id": "B1", "text": root.get_text().strip(), "images": []})
        )
    return soup, result


def original_blocks(html, url):
    soup = soup_document(html, original=True)
    roots = [
        n
        for n in soup.body.select("main,article.bulletin_main")
        if not n.find_parent(["main"])
        and not any(
            p.name == "article" and "bulletin_main" in p.get("class", [])
            for p in n.parents
        )
    ]
    roots = roots or [soup.body]
    result = []
    version = digest(html, 12)

    def add(block):
        result.append({**block, "id": f"original-{version}-{len(result) + 1}"})

    def image_at(node):
        for field in ("data-src", "src"):
            if not node.get(field):
                continue
            href = urljoin(url, node[field])
            parsed = urlsplit(href)
            if (
                parsed.scheme == "https"
                and parsed.hostname in IMAGE_HOSTS
                and not parsed.username
                and not parsed.password
            ):
                return {"image": href, "text": node.get("alt", "")}
        return None

    def table_parts(nodes):
        parts = []
        for node in nodes:
            if isinstance(node, Comment):
                continue
            if isinstance(node, NavigableString):
                parts.append(str(node))
            elif isinstance(node, Tag):
                if node.name == "img":
                    if image := image_at(node):
                        parts.append(image)
                else:
                    nested = table_parts(node.children)
                    if node.name in {
                        "table",
                        "caption",
                        "thead",
                        "tbody",
                        "tfoot",
                        "tr",
                        "th",
                        "td",
                        "br",
                        "p",
                        "ul",
                        "ol",
                        "li",
                    }:
                        part = {"tag": node.name, "children": nested}
                        if node.name in {"th", "td"}:
                            part.update(
                                colspan=int(node.get("colspan", 0)),
                                rowspan=int(node.get("rowspan", 0)),
                            )
                        parts.append(part)
                    else:
                        parts.extend(nested)
        return parts

    def walk(nodes):
        pending = ""

        def flush():
            nonlocal pending
            if value := clean(pending):
                add({"text": value})
            pending = ""

        for node in nodes:
            if isinstance(node, Comment):
                continue
            if isinstance(node, NavigableString):
                pending += str(node)
            elif isinstance(node, Tag):
                if node.name == "img":
                    flush()
                    if image := image_at(node):
                        add(image)
                elif node.name == "table":
                    flush()
                    add({"table": table_parts([node])})
                elif re.fullmatch(r"h[1-6]", node.name):
                    flush()
                    if value := clean(node.get_text()):
                        add({"heading": True, "text": value})
                    for img in node.find_all("img"):
                        if image := image_at(img):
                            add(image)
                elif node.name in {
                    "main",
                    "div",
                    "section",
                    "article",
                    "header",
                    "footer",
                    "aside",
                    "p",
                    "blockquote",
                    "ul",
                    "ol",
                    "li",
                    "br",
                    "hr",
                } or node.select_one("img,table,div,section,p,h1,h2,h3,h4,h5,h6"):
                    flush()
                    walk(node.children)
                else:
                    pending += node.get_text()
        flush()

    for root in roots:
        walk(root.children)
    return result


def as_sources(blocks, scope):
    return [{**block, "scope": scope} for block in blocks]


def comparable(value):
    return re.sub("[×x]", "×", clean(unicodedata.normalize("NFKC", value)), flags=re.I)


def merge_manual(items, entries):
    by_id = {i["id"]: i for i in items}
    for entry in entries:
        original = by_id.get(entry.get("fromActivityId"))
        if original and original["id"] != entry["id"]:
            original["methods"] = [
                m for m in original["methods"] if m["id"] != entry["methods"][0]["id"]
            ]
        current = by_id.get(entry["id"])
        if current is None:
            by_id[entry["id"]] = entry
        else:
            by_id[entry["id"]] = {
                **current,
                "methods": list(
                    {m["id"]: m for m in current["methods"] + entry["methods"]}.values()
                ),
                "sources": list(
                    {s["id"]: s for s in current["sources"] + entry["sources"]}.values()
                ),
                "images": unique(current.get("images", []) + entry.get("images", [])),
            }
    return list(by_id.values())


def reconcile(items, entries):
    remapped = []
    for entry in entries:
        target = next(
            (
                i
                for i in items
                if i.get("legacyActivityId") == entry["id"]
                and any(
                    m.get("legacyId") == entry["methods"][0]["id"] for m in i["methods"]
                )
            ),
            None,
        )
        remapped.append(
            {**entry, "id": target["id"], "title": target["title"]} if target else entry
        )

    def matching(a, b):
        return re.sub(r"\s", "", comparable(a)) == re.sub(r"\s", "", comparable(b))

    for saved in merge_manual([], remapped):
        target = next((i for i in items if matching(i["title"], saved["title"])), None)
        if target is None:
            reviewed = {comparable(m["title"]) for m in saved["methods"]}
            covered = [i for i in items if comparable(i["title"]) in reviewed]
            if covered:
                periods = [
                    b for b in covered[0]["sources"] if b["scope"] == "版本共用期間"
                ]
                items = [i for i in items if i not in covered] + [
                    {
                        **saved,
                        "sources": list(
                            {b["id"]: b for b in saved["sources"] + periods}.values()
                        ),
                    }
                ]
            else:
                items.append(saved)
            continue

        def same(method, previous):
            overlap = len(set(method["sourceIds"]) & set(previous["sourceIds"]))
            return (
                method.get("legacyId") == previous["id"]
                or matching(previous["title"], method["title"])
                or (
                    overlap > 0
                    and overlap >= (len(method["sourceIds"]) + 1) // 2
                    and overlap >= (len(previous["sourceIds"]) + 1) // 2
                )
            )

        additions = [
            m
            for m in target["methods"]
            if not any(same(m, p) for p in saved["methods"])
        ]
        reviewed = []
        for method in saved["methods"]:
            inferred = next((m for m in target["methods"] if same(m, method)), {})
            reviewed.append(
                {
                    **{
                        k: inferred[k]
                        for k in ["dateSourceId", "inheritParticipation", "legacyId"]
                        if k in inferred
                    },
                    **method,
                }
            )
        sources = {s["id"]: s for s in target["sources"] + saved["sources"]}
        sources.update({s["id"]: s for s in target["sources"]})
        replacement = {
            **target,
            "id": saved["id"],
            "methods": reviewed + additions,
            "sources": sorted(sources.values(), key=lambda s: int(s["id"][1:])),
            "images": unique(target["images"] + saved["images"]),
        }
        items = [replacement if i is target else i for i in items]
    return items
