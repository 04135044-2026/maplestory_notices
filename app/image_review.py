"""Append-only human reviews, independent of imported activity versions."""

import sqlalchemy as sa

from app.image_cli import SCHEMA, validate
from app.image_schema import review_tables

urls, versions = review_tables(sa.MetaData())


def available(connection):
    inspector = sa.inspect(connection, raiseerr=False)
    if inspector is None:
        return False
    schema = (
        connection.get_execution_options()
        .get("schema_translate_map", {})
        .get(None, "public")
    )
    return inspector.has_table("image_reviews", schema=schema)


def latest(connection):
    result = {}
    for row in connection.execute(
        sa.select(versions).order_by(versions.c.id.desc())
    ).mappings():
        result.setdefault(row["sha256"], dict(row))
    return result


def append(connection, sha, content=None, *, unused=False):
    if not unused:
        validate(content, SCHEMA)
    connection.execute(
        versions.insert().values(sha256=sha, content=content, unused=unused)
    )


def public_content(connection):
    if not available(connection):
        return {}
    current = latest(connection)
    if not current:
        return {}
    return {
        row.url: current[row.sha256]["content"]
        for row in connection.execute(sa.select(urls))
        if row.sha256 in current and not current[row.sha256]["unused"]
    }


def quantity(row):
    value = row.get("limit")
    if value is None or value == "":
        return "圖上未標示"
    scope = {"M": "帳號共用", "W": "世界共用"}.get(row.get("limit_marker"))
    return f"剩餘 {value}（{scope}）" if scope else str(value)


FIELDS = {
    "name": "品名",
    "pack": "件數",
    "price": "價格",
    "currency": "貨幣",
    "limit": "剩餘數量",
    "limit_marker": "共用標記",
    "section": "分頁",
}


def display_content(content):
    import re

    from app.image_jobs import comparable

    def normalized(value):
        return re.sub(r"[\W_]", "", comparable(value))

    rows = content.get("rows", [])
    fields = [k for k in FIELDS if k == "name" or any(r.get(k) for r in rows)]
    tokens = [normalized(str(v)) for r in rows for v in r.values() if v]
    if content.get("title"):
        tokens.append(normalized(content["title"]))
    lines = []
    for line in content.get("text", "").splitlines():
        remainder = normalized(line)
        for token in sorted(tokens, key=len, reverse=True):
            remainder = remainder.replace(token, "")
        if remainder:
            lines.append(line)
    return {"fields": fields, "text": "\n".join(lines)}


def diff_values(left, right, paths):
    import json
    from collections import Counter
    from difflib import SequenceMatcher

    from markupsafe import Markup, escape

    from app.image_jobs import comparable

    def get(data, path):
        try:
            for key in path.strip("/").split("/"):
                data = data[int(key)] if isinstance(data, list) else data[key]
            if isinstance(data, dict):
                return json.dumps(data, ensure_ascii=False)
            return "\n".join(data) if isinstance(data, list) else str(data or "")
        except (KeyError, IndexError, TypeError):
            return ""

    result = []
    for path in paths:
        if not path.startswith("/"):
            continue
        a, b = get(left, path), get(right, path)
        if path == "/text":
            aa, bb = a.splitlines(), b.splitlines()
            shared = Counter(map(comparable, aa)) & Counter(map(comparable, bb))

            def remaining(lines, shared=shared):
                counts = shared.copy()
                result = []
                for line in lines:
                    key = comparable(line)
                    if counts[key]:
                        counts[key] -= 1
                    elif key:
                        result.append(line)
                return "\n".join(result)

            a, b = remaining(aa), remaining(bb)
        ah, bh = [], []
        for op, i, j, k, end in SequenceMatcher(
            None, a, b, autojunk=False
        ).get_opcodes():
            ah.append(
                escape(a[i:j])
                if op == "equal"
                else Markup("<mark>") + escape(a[i:j]) + Markup("</mark>")
            )
            bh.append(
                escape(b[k:end])
                if op == "equal"
                else Markup("<mark>") + escape(b[k:end]) + Markup("</mark>")
            )
        result.append(
            {
                "path": path,
                "left": a,
                "right": b,
                "left_full": get(left, path),
                "right_full": get(right, path),
                "left_html": Markup("").join(ah),
                "right_html": Markup("").join(bh),
            }
        )
    return result


def submitted_content(base, form, sha):
    def value(field, old):
        raw = form.get(f"{sha}-{field}", [old])[0]
        if (
            isinstance(raw, str)
            and isinstance(old, str)
            and raw.replace("\r\n", "\n") == old.replace("\r\n", "\n")
        ):
            return old
        return raw

    result = dict(base)
    result["kind"] = value("kind", base["kind"])
    for field in ("title", "text"):
        result[field] = value(field, base[field]) or (None if field == "title" else "")
    result["unreadable"] = value(
        "unreadable", "\n".join(base["unreadable"])
    ).splitlines()
    indices = form.get(f"{sha}-row", [str(i) for i in range(len(base["rows"]))])
    result["rows"] = [
        {
            k: form.get(f"{sha}-{i}-{k}", [""])[0] or ("" if k == "name" else None)
            for k in FIELDS
        }
        for i in indices
        if i != ""
    ]
    return result


def public_groups(connection):
    from app.image_jobs import images

    inspector = sa.inspect(connection, raiseerr=False)
    schema = (
        connection.get_execution_options()
        .get("schema_translate_map", {})
        .get(None, "public")
    )
    if inspector is None or not inspector.has_table("image_drafts", schema=schema):
        return {}
    return {
        row.url: row.classification["data"]
        for row in connection.execute(
            sa.select(urls.c.url, images.c.classification).join(
                images, urls.c.sha256 == images.c.sha256
            )
        )
        if row.classification and row.classification.get("data", {}).get("group")
    }
