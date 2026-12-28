"""Opt-in website retrieval using the same current states as the home page."""

import json
import math
import re

import sqlalchemy as sa

from app import models as m
from app.search import search_catalog
from app.search_terms import (
    APPEARANCE,
    REWARD_TYPES,
    SearchTerms,
    contains_terms,
    literal_contains,
    normalize_name,
    normalize_search,
    reward_matches,
    reward_type,
)
from app.term_store import load_terms

ACTIVE_STATES = {"進行中", "仍可領獎"}
SIMILAR_DISTANCE = 0.02
MAX_CONTEXT_JSON_CHARS = 60_000


def limit_contexts(contexts, question, now):
    """Count exactly the human JSON sent to the model; never split a block."""
    from app.image_evidence import append_images, public_contexts

    selected = []

    def fits(values):
        return (
            len(
                json.dumps(
                    {
                        "now": now.isoformat(),
                        "question": question,
                        "contexts": public_contexts(values),
                    },
                    ensure_ascii=False,
                )
            )
            <= MAX_CONTEXT_JSON_CHARS
        )

    if not fits([]):
        raise ValueError("Question exceeds the context JSON limit")
    for context in contexts:
        candidate = {**context, "blocks": []}
        if not fits([*selected, candidate]):
            return selected, True
        selected.append(candidate)
        for block in context["blocks"]:
            if "image_reference" in block:
                continue
            candidate["blocks"].append(block)
            if not fits(selected):
                candidate["blocks"].pop()
                return selected, True
    return selected, append_images(selected, contexts, question, fits)


def catalog(connection, now, terms=None):
    activities = search_catalog(
        connection, now=now, for_display=True, include_watches=False, terms=terms
    )
    dates = dict(
        connection.execute(
            sa.select(m.notice_registry.c.notice_id, m.notice_registry.c.published_date)
        ).all()
    )
    methods, by_activity = {}, {}
    for activity in activities:
        activity = {
            **activity,
            "published_date": str(dates.get(activity["notice_id"]) or ""),
        }
        by_activity[activity["activity_id"]] = activity
        for method in activity["overview_methods"]:
            methods[method["method_id"]] = {
                **method,
                "activity_title": activity["activity_title"],
                "notice_id": activity["notice_id"],
                "published_date": activity["published_date"],
            }
    return by_activity, methods


def priority(row):
    return 0 if row["state"] in ACTIVE_STATES else 1


def category_question(question, terms=None):
    return bool(
        (terms if terms is not None else SearchTerms()).category_labels(question)
    )


def order_keywords(rows):
    """Full names precede category hits; each group uses state, date, method ID."""
    rows = sorted(rows, key=lambda r: r["method_id"])
    rows = sorted(rows, key=lambda r: r["published_date"], reverse=True)
    rows = sorted(rows, key=priority)
    return sorted(rows, key=lambda r: not r.get("explicit_name_hit", False))


def newest(rows):
    # Stable two-pass ordering keeps deterministic identities when dates tie.
    return sorted(
        sorted(
            rows,
            key=lambda r: (
                r.get("distance", 0),
                r["activity_id"],
                r.get("method_id") or "",
            ),
        ),
        key=lambda r: r["published_date"],
        reverse=True,
    )


def order_candidates(rows):
    """Anchor each distance band at its minimum; avoid non-transitive comparators."""
    result = []
    remaining = sorted(
        rows, key=lambda r: (r.get("distance", 0), r.get("method_id") or "")
    )
    while remaining:
        edge = remaining[0].get("distance", 0) + SIMILAR_DISTANCE
        band, rest = [], []
        for row in remaining:
            (band if row.get("distance", 0) <= edge else rest).append(row)
        result.extend(sorted(newest(band), key=priority))
        remaining = rest
    return result


def keyword_methods(connection, question, methods, terms=None):
    terms = terms if terms is not None else load_terms(connection)
    needle = normalize_search(terms.expand_query(question))
    aliases = terms.matched_aliases(question)
    categories = {
        normalize_search(term)
        for term in (*REWARD_TYPES, *APPEARANCE.pattern.split("|"))
    }

    def full_name(value):
        name = normalize_search(value or "")
        clean = normalize_name(value or "")
        return (
            len(name) >= 2
            and name not in categories
            and (
                name in needle
                or len(clean) >= 2
                and clean not in categories
                and literal_contains(needle, clean)
            )
        )

    quoted = {
        normalize_search(value) for value in re.findall(r"「([^「」]+)」", question)
    }
    quoted = {value for value in quoted if len(value) >= 2 and value not in categories}
    query_terms = (
        set(terms.aliases)
        | categories
        | {normalize_name(r["term"]) for r in terms.categories}
    )
    query_terms = {term for term in query_terms if term and term in needle}
    query_terms.update(normalize_name(s) for s in terms.category_words(question))
    rewards = connection.execute(
        sa.select(m.rewards)
        .join(m.activities, m.rewards.c.activity_id == m.activities.c.id)
        .join(
            m.activity_versions,
            sa.and_(
                m.rewards.c.activity_version_id == m.activity_versions.c.id,
                m.activities.c.snapshot_id == m.activity_versions.c.snapshot_id,
                m.activities.c.source_fingerprint
                == m.activity_versions.c.source_fingerprint,
                m.activities.c.result_fingerprint
                == m.activity_versions.c.result_fingerprint,
            ),
        )
    ).mappings()
    explicit = {
        mid
        for mid, row in methods.items()
        if any(
            full_name(row.get(field)) for field in ("activity_title", "method_title")
        )
    }
    hits = set(explicit)
    hits.update(
        mid
        for mid, row in methods.items()
        if any(
            contains_terms(row.get(field) or "", a["also_find"], a["exclude_terms"])
            for a in aliases
            for field in ("activity_title", "method_title")
        )
    )
    for reward in rewards:
        mid = reward["method_id"]
        if mid not in methods:
            continue
        if (
            terms.classes is not None
            and terms.classify(reward["name"], reward["category"])["not_item"]
        ):
            continue
        name = normalize_search(reward["name"] or "")
        category = normalize_name(
            reward_type(reward["name"], reward["category"], terms=terms)
        )
        if full_name(name) or (
            normalize_name(name).endswith("交換券")
            and full_name(normalize_name(name).removesuffix("交換券"))
        ):
            explicit.add(mid)
            hits.add(mid)
        category_hit = (
            terms.matches_category(reward["name"], question)
            if terms.classes is not None and category_question(question, terms)
            else any(
                reward_matches(reward, term, terms=terms) or term in category
                for term in query_terms
            )
        )
        if (len(name) >= 2 and name in needle) or category_hit:
            hits.add(mid)
    # V2 official reward tables can contain names not normalized into rewards.
    # Read their linked official blocks in one batch, never agent fallback text.
    links, blocks = m.method_blocks, m.activity_blocks
    texts = connection.execute(
        sa.select(links.c.method_id, m.original_blocks.c.text)
        .select_from(
            links.join(
                blocks,
                sa.and_(
                    links.c.activity_id == blocks.c.activity_id,
                    links.c.activity_version_id == blocks.c.activity_version_id,
                    links.c.source_id == blocks.c.source_id,
                ),
            )
            .join(m.original_blocks, blocks.c.block_id == m.original_blocks.c.id)
            .join(
                m.activity_versions,
                links.c.activity_version_id == m.activity_versions.c.id,
            )
            .join(
                m.activities,
                sa.and_(
                    links.c.activity_id == m.activities.c.id,
                    m.activities.c.snapshot_id == m.activity_versions.c.snapshot_id,
                    m.activities.c.source_fingerprint
                    == m.activity_versions.c.source_fingerprint,
                    m.activities.c.result_fingerprint
                    == m.activity_versions.c.result_fingerprint,
                ),
            )
        )
        .where(
            links.c.role.in_(["own", "shared"]),
            m.activities.c.needs_reanalysis.is_(False),
        )
    )
    for mid, text in texts:
        if mid not in methods:
            continue
        if any(literal_contains(text, value) for value in quoted):
            explicit.add(mid)
            hits.add(mid)
        if terms.classes is not None and category_question(question, terms):
            if any(
                terms.matches_category(cell.strip(), question)
                for line in text.splitlines()
                for cell in line.split("|")
            ):
                hits.add(mid)
            continue
        appearance = any(term in needle for term in ("外觀", "點裝")) and any(
            contains_terms(text, [s]) for s in terms.category_words("外觀")
        )
        if appearance or any(
            reward_matches({"name": text}, term, terms=terms) for term in query_terms
        ):
            hits.add(mid)
    from app.image_evidence import live

    for image in live(connection):
        names = [
            r.get("name", "")
            for r in image["image_reference"]["content"].get("rows", [])
        ]
        title = image["image_reference"]["content"].get("title") or ""
        if (
            (len(normalize_search(title)) >= 4 and full_name(title))
            or any(full_name(name) for name in names)
            or any(literal_contains(image["search_text"], value) for value in quoted)
        ):
            for mid, method in methods.items():
                if method["activity_id"] == image["activity_id"] and (
                    not image["methods"] or mid in image["methods"]
                ):
                    hits.add(mid)
                    explicit.add(mid)
    return [{**methods[mid], "explicit_name_hit": mid in explicit} for mid in hits]


def retrieve(
    connection,
    question,
    vectors,
    *,
    now,
    include_all=False,
    limit=5,
    catalog_data=None,
    terms=None,
):
    terms = terms if terms is not None else load_terms(connection)
    _, methods = (
        catalog_data if catalog_data is not None else catalog(connection, now, terms)
    )
    allowed = {
        mid: row
        for mid, row in methods.items()
        if include_all or row["state"] in ACTIVE_STATES
    }
    vectors = [
        {**allowed[row["method_id"]], **row}
        for row in vectors
        if row["method_id"] in allowed and math.isfinite(row["distance"])
    ]
    names = order_keywords(keyword_methods(connection, question, allowed, terms))
    ordered = names + order_candidates(vectors)
    seen, selected = set(), []
    for row in ordered:
        if row["method_id"] not in seen:
            selected.append(row)
            seen.add(row["method_id"])
    is_category = category_question(question, terms)
    selected = selected[
        : max(5, len({r["method_id"] for r in names})) if is_category else limit
    ]
    return {
        "results": selected,
        "not_found": not selected,
        "name_hit": bool(names),
        "category_query": is_category,
        "top1_distance": vectors[0]["distance"] if vectors else None,
        "name_results": names,
        "ranking": vectors,
    }


def activity_targets(connection, activity_id, *, now, include_all=False):
    activities, _ = catalog(connection, now)
    current = activities.get(activity_id)
    if current is None:
        return []
    siblings = [
        row
        for aid, row in activities.items()
        if aid != activity_id
        and row["notice_id"] == current["notice_id"]
        and (include_all or row["state"] in ACTIVE_STATES)
    ]
    return [
        {"activity_id": row["activity_id"], "method_id": None}
        for row in [current, *order_candidates(siblings)]
    ]
