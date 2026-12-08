"""Name-first method retrieval and an explicit top-one rejection boundary."""

import math

from app.retrieval import rank
from app.search import search_catalog
from app.term_store import load_terms


def merge_results(names, vectors, threshold=None, limit=12):
    if threshold is not None and not math.isfinite(threshold):
        raise ValueError("Threshold must be finite or None")
    if limit < 1:
        raise ValueError("Method limit must be positive")
    name_hit = bool(names)
    top1 = vectors[0]["distance"] if vectors else None
    rejected = not name_hit and (
        not vectors or threshold is not None and top1 > threshold
    )
    activities, methods, seen_activities, seen_methods = [], [], set(), set()
    for row in [*names, *vectors]:
        mid = row.get("method_id")
        if mid:
            if mid not in seen_methods:
                methods.append(row)
                seen_methods.add(mid)
        elif row["activity_id"] not in seen_activities:
            activities.append(row)
            seen_activities.add(row["activity_id"])
    # Activity-only name hits keep their real identity and never consume a
    # method rank. The scorer independently skips their null method IDs.
    return {
        "results": [] if rejected else activities + methods[:limit],
        "not_found": rejected,
        "name_hit": name_hit,
        "top1_distance": top1,
    }


def hybrid_search(
    connection,
    question,
    embeddings,
    model_name,
    revision,
    composition,
    *,
    now,
    threshold=None,
    site_options=None,
):
    terms = load_terms(connection)
    retrieval_query = terms.expand_query(question)
    if site_options is not None:
        from app.site_retrieval import retrieve

        vectors = rank(
            connection,
            embeddings.embed_query(retrieval_query),
            model_name,
            revision,
            composition,
        )
        return retrieve(
            connection, question, vectors, now=now, terms=terms, **site_options
        )
    names = search_catalog(
        connection, question, now=now, terms=terms, retrieval_aliases=True
    )
    names = [{k: row[k] for k in ("activity_id", "method_id")} for row in names]
    vectors = rank(
        connection,
        embeddings.embed_query(retrieval_query),
        model_name,
        revision,
        composition,
    )
    return {
        **merge_results(names, vectors, threshold),
        "name_results": names,
        "ranking": vectors,
    }
