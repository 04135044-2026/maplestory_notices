"""Saved official rows and activity cards, independent of model generation."""

import sqlalchemy as sa

from app import models as m
from app.overview import activity_deadline
from app.search_terms import SearchTerms, contains_terms
from app.site_retrieval import ACTIVE_STATES, catalog, category_question
from app.term_store import load_terms

TABLE_CARD_ROW_LIMIT = 30


def category_terms(question, terms=None):
    return (terms if terms is not None else SearchTerms()).category_words(question)


def official_table_rows(connection, question, contexts, terms=None):
    """Only use own/shared links and complete blocks actually in the human JSON."""
    terms = terms if terms is not None else load_terms(connection)
    if not category_question(question, terms):
        return []
    words = category_terms(question, terms)
    block_ids = {b["id"] for context in contexts for b in context["blocks"]}
    if not block_ids:
        return []
    links, blocks, versions, activities = (
        m.method_blocks,
        m.activity_blocks,
        m.activity_versions,
        m.activities,
    )
    query = (
        sa.select(links.c.activity_id, links.c.method_id, blocks.c.block_id)
        .select_from(
            links.join(
                blocks,
                sa.and_(
                    links.c.activity_id == blocks.c.activity_id,
                    links.c.activity_version_id == blocks.c.activity_version_id,
                    links.c.snapshot_id == blocks.c.snapshot_id,
                    links.c.source_id == blocks.c.source_id,
                ),
            )
            .join(versions, links.c.activity_version_id == versions.c.id)
            .join(
                activities,
                sa.and_(
                    links.c.activity_id == activities.c.id,
                    activities.c.snapshot_id == versions.c.snapshot_id,
                    activities.c.source_fingerprint == versions.c.source_fingerprint,
                    activities.c.result_fingerprint == versions.c.result_fingerprint,
                ),
            )
        )
        .where(
            links.c.role.in_(["own", "shared"]),
            activities.c.needs_reanalysis.is_(False),
            blocks.c.block_id.in_(block_ids),
        )
        .order_by(links.c.method_id, blocks.c.block_id)
    )
    owners = {}
    for aid, mid, bid in connection.execute(query):
        owners.setdefault((aid, bid), []).append(mid)
    rows, seen = [], set()
    for context in contexts:
        aid, mid = context["activity_id"], context.get("method_id")
        for block in context["blocks"]:
            methods = owners.get((aid, block["id"]), [])
            methods = [
                candidate for candidate in methods if mid is None or candidate == mid
            ]
            if not methods:
                continue
            lines = block["text"].splitlines()
            header = lines[0].strip() if lines and "|" in lines[0] else None
            for index, line in enumerate(lines):
                key = (aid, block["id"], index)
                if key in seen or (index == 0 and header):
                    continue
                cells = [cell.strip() for cell in line.split("|")]
                matched = (
                    any(terms.matches_category(cell, question) for cell in cells)
                    if terms.classes is not None
                    else contains_terms(line, words)
                )
                if matched:
                    seen.add(key)
                    text = line.strip()
                    if terms.slot_targets(question) and any(
                        terms.classify(cell)["fine"] == "點裝"
                        and terms.cash_slot(cell)["slot"] == "套組"
                        and terms.slot_matches(cell, question)
                        for cell in cells
                    ):
                        from app.cash_slots import SET_NOTE

                        text += f"（{SET_NOTE}）"
                    rows.append(
                        {
                            "activity_id": aid,
                            "method_id": methods[0],
                            "block_id": block["id"],
                            "row_index": index,
                            "text": text,
                            "header": header,
                        }
                    )
    return rows


def sections(cards):
    ordered = sorted(cards, key=lambda c: c["activity_id"] or "")
    ordered.sort(key=lambda c: c["published_date"], reverse=True)
    return [
        {
            "title": title,
            "cards": [c for c in ordered if (c["state"] in ACTIVE_STATES) == active],
        }
        for title, active in [("可以取得", True), ("已結束／尚未開始", False)]
        if any((c["state"] in ACTIVE_STATES) == active for c in ordered)
    ]


def activity_cards(connection, facts, table_rows, now):
    ids = {source["activity_id"] for fact in facts for source in fact["sources"]}
    ids.update(row["activity_id"] for row in table_rows)
    activities = catalog(connection, now)[0] if ids else {}

    def card(aid, title=None):
        return {
            **activities.get(
                aid,
                {
                    "activity_id": aid,
                    "activity_title": title or "官方活動",
                    "state": "時間待確認",
                    "participation_text": "公告未載明",
                    "published_date": "",
                    "expiring_soon": False,
                },
            ),
            "facts": [],
            "answer_terms": [],
            "sources": [],
            "rows": [],
            "headers": [],
        }

    fact_cards = {}
    for fact in facts:
        first = next(iter(fact["sources"]), {})
        aid = first.get("activity_id")
        target = fact_cards.setdefault(aid, card(aid, first.get("activity_title")))
        target["facts"].append(fact)
        terms = [
            term
            for term in fact.get("answer_terms", [])
            if isinstance(term, str)
            and term.strip()
            and term in fact["text"]
            and any(term in source["text"] for source in fact["sources"])
        ]
        target["answer_terms"] = list(dict.fromkeys(target["answer_terms"] + terms))
        for source in fact["sources"]:
            if source not in target["sources"]:
                target["sources"].append(source)
    table_cards = {}
    for row in table_rows:
        aid = row["activity_id"]
        target = table_cards.setdefault(aid, card(aid))
        target["rows"].append(row)
    for target in table_cards.values():
        target["remaining_rows"] = max(0, len(target["rows"]) - TABLE_CARD_ROW_LIMIT)
        target["rows"] = target["rows"][:TABLE_CARD_ROW_LIMIT]
        target["headers"] = list(
            dict.fromkeys(row["header"] for row in target["rows"] if row.get("header"))
        )
    for target in fact_cards.values():
        target["sources"] = [
            {
                **source,
                "answer_lines": [
                    {
                        "text": line,
                        "matched": any(
                            term in line
                            for fact in target["facts"]
                            if source in fact["sources"]
                            for term in fact.get("answer_terms", [])
                            if isinstance(term, str)
                            and term.strip()
                            and term in fact["text"]
                        ),
                    }
                    for line in source["text"].splitlines()
                ],
            }
            for source in target["sources"]
        ]
    for target in [*fact_cards.values(), *table_cards.values()]:
        target["deadline"] = activity_deadline(target)
    return {
        "fact_sections": sections(fact_cards.values()),
        "table_sections": sections(table_cards.values()),
        "table_activity_count": len(table_cards),
    }
