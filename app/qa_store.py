"""Durable question state and quota counters; never persist credential values."""

from uuid import uuid4

import sqlalchemy as sa
from fastapi import HTTPException
from sqlalchemy.dialects.postgresql import insert

from app import models as m
from app.notice_jobs import write_lock
from app.periods import TAIPEI
from app.qa_answer_cards import activity_cards
from app.qa_keys import protect_payload
from app.search_terms import normalize_search
from app.site_retrieval import category_question
from app.term_store import load_terms

LABELS = {"pending": "等待中", "running": "回答中", "done": "完成", "failed": "失敗"}


def available(connection):
    if connection is None:
        return False
    schema = (
        connection.get_execution_options()
        .get("schema_translate_map", {})
        .get(None, "public")
    )
    inspector = sa.inspect(connection)
    # Two fixed catalog reads, including readiness of the new scope column.
    return inspector.has_table("qa_daily_usage", schema=schema) and bool(
        connection.scalar(
            sa.text(
                "SELECT count(*)=2 FROM information_schema.columns "
                "WHERE table_schema=:schema AND table_name='qa_questions' "
                "AND column_name IN ('include_all', 'step')"
            ),
            {"schema": schema},
        )
    )


def require_ready(connection):
    if not available(connection):
        raise HTTPException(
            503, "問答尚未啟用，請先升級至 0020_qa_scope_and_progress。"
        )


def used_today(connection, now):
    return (
        connection.scalar(
            sa.select(m.qa_daily_usage.c.used).where(
                m.qa_daily_usage.c.day == now.astimezone(TAIPEI).date()
            )
        )
        or 0
    )


def progress(connection, row):
    ahead = 0
    if row["status"] == "pending":
        ahead = connection.scalar(
            sa.select(sa.func.count())
            .select_from(m.qa_questions)
            .where(
                sa.or_(
                    m.qa_questions.c.status == "running",
                    sa.and_(
                        m.qa_questions.c.status == "pending",
                        sa.tuple_(m.qa_questions.c.asked_at, m.qa_questions.c.id)
                        < sa.tuple_(row["asked_at"], row["id"]),
                    ),
                )
            )
        )
    return {"status": row["status"], "step": row["step"], "queue_position": ahead}


def question(connection, question_id):
    require_ready(connection)
    row = (
        connection.execute(
            sa.select(m.qa_questions).where(m.qa_questions.c.id == question_id)
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        raise HTTPException(404, "找不到這個問題")
    return dict(row)


def submit_question(
    transactions, text, activity_id, source, now, limit, *, include_all=False
):
    if source is None:
        raise HTTPException(422, "尚未設定 Gemini 金鑰")
    text = text.strip()
    if not text or len(text) > 300:
        raise HTTPException(422, "問題必須為 1～300 字")
    with transactions() as connection:
        require_ready(connection)
        write_lock(connection)
        if activity_id:
            current = connection.scalar(
                sa.select(m.activities.c.id)
                .join(
                    m.activity_versions,
                    sa.and_(
                        m.activities.c.id == m.activity_versions.c.activity_id,
                        m.activities.c.snapshot_id == m.activity_versions.c.snapshot_id,
                        m.activities.c.source_fingerprint
                        == m.activity_versions.c.source_fingerprint,
                        m.activities.c.result_fingerprint
                        == m.activity_versions.c.result_fingerprint,
                    ),
                )
                .where(
                    m.activities.c.id == activity_id,
                    m.activity_versions.c.payload["method_ids"] != [],
                )
            )
            if current is None:
                raise HTTPException(404, "找不到這個活動")
        used = used_today(connection, now)
        if used >= limit:
            raise HTTPException(429, f"今日已用 {used}／{limit} 題，已達每日上限。")
        day = now.astimezone(TAIPEI).date()
        connection.execute(
            insert(m.qa_daily_usage)
            .values(day=day, used=1)
            .on_conflict_do_update(
                index_elements=[m.qa_daily_usage.c.day],
                set_={"used": m.qa_daily_usage.c.used + 1},
            )
        )
        question_id = uuid4().hex
        connection.execute(
            m.qa_questions.insert().values(
                id=question_id,
                question=protect_payload(text, source),
                include_all=include_all,
                activity_id=activity_id,
                status="pending",
                asked_at=now,
                key_source=source.kind,
                now=now,
            )
        )
    return question_id


def candidate_links(connection, ids):
    ids = list(dict.fromkeys(ids))[:5]
    titles = dict(
        connection.execute(
            sa.select(m.activities.c.id, m.activities.c.title).where(
                m.activities.c.id.in_(ids)
            )
        ).all()
    )
    return [{"activity_id": aid, "title": titles[aid]} for aid in ids if aid in titles]


def answer_view(connection, row):
    answer = row.get("answer") or {}
    citations = answer.get("citations", [])
    from app.image_evidence import STALE
    from app.image_review import public_content

    image_contents = (
        public_content(connection)
        if any("image_reference" in c for c in citations)
        else {}
    )

    def citation_text(citation):
        if "time_reference" in citation:
            return citation["time_reference"]["text"]
        ref = citation.get("image_reference")
        if ref:
            stale = image_contents.get(ref["url"]) != ref["content"]
            return ref["text"] + ("\n" + STALE if stale else "")
        return blocks.get(citation["block_id"], {}).get("text", "")

    blocks = {
        r["id"]: dict(r)
        for r in connection.execute(
            sa.select(m.original_blocks.c.id, m.original_blocks.c.text).where(
                m.original_blocks.c.id.in_([c["block_id"] for c in citations])
            )
        ).mappings()
    }
    activities = dict(
        connection.execute(
            sa.select(m.activities.c.id, m.activities.c.title).where(
                m.activities.c.id.in_([c["activity_id"] for c in citations])
            )
        ).all()
    )
    methods = dict(
        connection.execute(
            sa.select(m.methods.c.id, m.methods.c.title).where(
                m.methods.c.id.in_(
                    [c["method_id"] for c in citations if c.get("method_id")]
                )
            )
        ).all()
    )
    facts = []
    for fact in answer.get("facts", []):
        sources = []
        seen = set()
        ordered_citations = [
            citation
            for bid in fact["block_ids"]
            for citation in citations
            if citation["block_id"] == bid
        ]
        for citation in ordered_citations:
            key = (
                citation["activity_id"],
                citation.get("method_id"),
                citation["block_id"],
            )
            if citation["block_id"] not in fact["block_ids"] or key in seen:
                continue
            seen.add(key)
            sources.append(
                {
                    **citation,
                    "activity_title": activities.get(
                        citation["activity_id"], "官方活動"
                    ),
                    "method_title": methods.get(citation.get("method_id")),
                    "text": citation_text(citation),
                }
            )
        facts.append({**fact, "sources": sources})
    # New answers carry the label used at generation time. Old answers retain
    # their original broad appearance label, even after terminology changes.
    if "table_category" in answer:
        table_category = answer["table_category"]
        is_category = bool(table_category)
    else:
        terms = load_terms(connection)
        is_category = category_question(row["question"], terms)
        table_category = (
            "外觀"
            if any(t in normalize_search(row["question"]) for t in ("外觀", "點裝"))
            else "、".join(terms.category_labels(row["question"]))
        )
    return {
        "facts": facts,
        "invalid_fact_count": answer.get("invalid_fact_count", 0),
        **activity_cards(
            connection,
            facts,
            answer.get("table_rows", []) if is_category else [],
            row["now"],
        ),
        "table_reward_mode": "methods_truncated" in answer,
        "table_rows_available": is_category and "table_rows" in answer,
        "table_category": table_category,
    }
