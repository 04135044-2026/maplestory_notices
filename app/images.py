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


def attach_images(note, context, evidence, records, *, template=None, links=()):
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
            "src": "/images/" + sha if sha else url,
            "sha256": sha,
            "caption": record.get("appearance") or "官方原圖",
            "method_id": method_id,
            "verified_text": {
                "text": verified["text"],
                "method_id": verified.get("methodId"),
            }
            if verified
            else None,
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
        method["images"] = take(
            context["method_images"].get(method["id"], []), method["id"]
        )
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
