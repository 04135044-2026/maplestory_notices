"""Read-only official image projection; never fetch remote image bytes."""

from urllib.parse import urlsplit

from app.node_backup.html import IMAGE_HOSTS

IMAGE_MIMES = {"image/png", "image/jpeg", "image/webp", "image/gif"}


def official_image_url(url):
    if (
        not isinstance(url, str)
        or any(c.isspace() or ord(c) < 32 for c in url)
        or "\\" in url
    ):
        return False
    try:
        parsed = urlsplit(url)
        return (
            parsed.scheme == "https"
            and parsed.hostname in IMAGE_HOSTS
            and parsed.path.lower().rstrip("/")
            not in {"/bulletin", "/event", "/eventad"}
            and parsed.port in (None, 443)
            and not parsed.username
            and not parsed.password
        )
    except ValueError:
        return False


def image_urls(value):
    if isinstance(value, dict):
        if value.get("image"):
            yield value["image"]
        yield from value.get("images", [])
        for key, nested in value.items():
            if key not in {"image", "images"}:
                yield from image_urls(nested)
    elif isinstance(value, list):
        for nested in value:
            yield from image_urls(nested)


def attach_images(
    note, context, evidence, records, *, template=None, links=(), is_v2=False
):
    """Match Node's own-image/placed order while retaining shared activity images."""
    placed = set()
    shop_images = set(context["shop_images"])
    # Revision 6 stored an empty shop_images list for the parsed templates.
    # Recover Node's default selection from already loaded ownership metadata.
    shop_methods = set()
    if template and template.startswith("beanfun-eventad-") and "商店" in note["title"]:
        shop_methods = {method["id"] for method in note["methods"]}
    elif template == "beanfun-event-layout-v1":
        shop_methods = {
            method["id"] for method in note["methods"] if "商店" in method["title"]
        }
    if is_v2:
        shop_methods = {
            method["id"]
            for method in note["methods"]
            if "商店" in note["title"] or "商店" in method["title"]
        }
    for mid in shop_methods:
        shop_images.update(context["method_images"].get(mid, []))
    for link in links:
        if link["method_id"] in shop_methods and link["role"] == "own":
            source = evidence.get(link["source_id"])
            if source:
                shop_images.update(image_urls(source["structure"]))

    def descriptor(url, method_id=None):
        if not official_image_url(url):
            return None
        record = records.get(url, {})
        sha = record.get("asset_sha256")
        verified = (record.get("verified_text") or {}).get(note["id"])
        if verified and (
            verified.get("version") != record.get("version")
            or (
                context["announcement"]
                and verified.get("snapshot") != context["snapshot"]
            )
        ):
            verified = None
        return {
            "url": url,
            "src": url if is_v2 else "/images/" + sha if sha else url,
            "official_url": note.get("official_url") if is_v2 else None,
            "sha256": sha,
            "caption": record.get("appearance") or "官方原圖",
            "method_id": method_id,
            "verified_text": {
                "text": verified["text"],
                "method_id": verified.get("methodId"),
            }
            if verified
            else None,
            "reviewed_content": record.get("reviewed_content"),
        }

    def selected(url):
        record = records.get(url, {})
        flag = (
            (record.get("selected_for") or {}).get(note["id"]) is True
            if context["announcement"]
            else (
                record.get("selected")
                if record.get("selected") is not None
                else url in shop_images
            )
        )
        return flag

    def take(urls, mid=None):
        result = []
        for url in urls:
            if url in placed or not selected(url):
                continue
            placed.add(url)
            image = descriptor(url, mid)
            if image:
                result.append(image)
        return result

    for method in note["methods"]:
        own_urls = list(
            dict.fromkeys(
                url
                for link in links
                if link["method_id"] == method["id"] and link["role"] == "own"
                for url in image_urls(
                    (evidence.get(link["source_id"]) or {}).get("structure", {})
                )
            )
        )
        method["images"] = take(
            list(
                dict.fromkeys(
                    context["method_images"].get(method["id"], [])
                    + (own_urls if is_v2 else [])
                )
            ),
            method["id"],
        )
        if is_v2:
            method["collapsed_images"] = [
                image
                for url in own_urls
                if url not in placed and (image := descriptor(url, method["id"]))
            ]
            placed.update(image["url"] for image in method["collapsed_images"])
    note["images"] = take(context["images"])
    # Enrich all evidence before the HTML projection deduplicates source objects.
    for source in evidence.values():
        source["images"] = [
            image
            for url in dict.fromkeys(image_urls(source["structure"]))
            if (image := descriptor(url))
        ]
        for image in source["images"]:
            image["alt"] = source.get("text") or image["caption"]
    if is_v2:
        # Every own image has one visible entry point, including the originals.
        for source in evidence.values():
            source["images"] = [
                image
                for image in source["images"]
                if image["url"] not in placed
                or records.get(image["url"], {}).get("saved_group", {}).get("group")
                == "unused"
            ]


def attach_appearances(note, context, evidence, records, links):
    """Project only explicitly saved appearance groups, preserving original sources."""
    groups = {
        url: r["saved_group"]
        for url, r in records.items()
        if r.get("saved_group", {}).get("group") == "appearance"
    }
    placed = {
        url
        for url, r in records.items()
        if r.get("saved_group", {}).get("group") == "unused"
    }
    excluded = set(placed)

    def take(urls):
        result = []
        for url in urls:
            if url not in groups or url in placed or not official_image_url(url):
                continue
            placed.add(url)
            result.append({"url": url, "title": groups[url].get("title") or "外觀圖"})
            if records[url].get("reviewed_content"):
                result[-1]["reviewed_content"] = records[url]["reviewed_content"]
        return result

    for method in note["methods"]:
        candidates = list(context["method_images"].get(method["id"], []))
        for link in links:
            if link["method_id"] == method["id"] and link["role"] == "own":
                candidates.extend(
                    image_urls(
                        (evidence.get(link["source_id"]) or {}).get("structure", {})
                    )
                )
        method["appearances"] = take(candidates)
    candidates = list(context["images"])
    for source in evidence.values():
        candidates.extend(image_urls(source["structure"]))
    note["appearances"] = take(candidates)
    for owner in [note, *note["methods"]]:
        for field in ["images", "collapsed_images"]:
            owner[field] = [
                image for image in owner.get(field, []) if image["url"] not in placed
            ]
    for source in evidence.values():
        source["images"] = [
            image
            for image in source["images"]
            if image["url"] not in placed or image["url"] in excluded
        ]
