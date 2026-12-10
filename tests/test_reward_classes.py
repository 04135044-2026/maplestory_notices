"""Classification precedence, history, schema guards and strict model output."""

import hashlib
import json
from datetime import UTC, datetime

import pytest
import sqlalchemy as sa
from alembic import command
from pydantic import ValidationError
from test_site_qa import NOW
from test_site_qa import web as web
from test_summary_apply import HTML, reimport
from test_summary_apply import summary_db as summary_db
from test_term_rules import insert_rewards

from app import models as m
from app.config import ROOT
from app.qa_answer_cards import official_table_rows
from app.reward_class_store import (
    apply_models,
    save_correction,
    unclassified_candidates,
)
from app.reward_classes import FINE_CLASSES
from app.reward_classify import (
    PRINCIPLES_SHA256,
    PROMPT_SHA256,
    PROMPT_VERSION,
    Batch,
    build_prompt,
    candidates,
    classify,
)
from app.search import search_catalog
from app.search_terms import SearchTerms, normalize_name, reward_matches, reward_type
from app.term_store import load_terms, save_category_term


def test_prompt_and_approved_principles_match_frozen_version_record():
    versions = json.loads(
        (ROOT / "eval/reward-classes-prompts.json").read_text(encoding="utf-8")
    )
    latest = versions["versions"][-1]
    assert latest["version"] == PROMPT_VERSION and latest["frozen_for_generation"]
    assert not latest["frozen_for_test"] and not latest["evaluated"]
    assert "test_result" not in latest
    assert latest["prompt_sha256"] == PROMPT_SHA256
    assert latest["principles_sha256"] == PRINCIPLES_SHA256
    assert (
        hashlib.sha256(
            (ROOT / "eval/reward-classes-principles.md").read_bytes()
        ).hexdigest()
        == PRINCIPLES_SHA256
    )
    old = next(
        r
        for r in versions["versions"]
        if r["version"] == "reward-class-v2-b038aeb7adea"
    )
    archived = (ROOT / "eval/reward-classes-principles-v2.md").read_bytes()
    assert hashlib.sha256(archived).hexdigest() == old["principles_sha256"]
    assert (
        hashlib.sha256(build_prompt(archived.decode()).encode()).hexdigest()
        == old["prompt_sha256"]
    )
    assert old["test_result"]["runs"] == 1


def test_precedence_and_normalized_variants():
    key = normalize_name("特殊名譽勳章(1個)")
    terms = SearchTerms(
        categories=[dict(term="勳章", category="稱號與勳章")],
        classes={key: dict(fine="活動貨幣", not_item=False)},
        corrections={key: dict(fine="強化道具", not_item=False)},
    )
    assert terms.classify("特殊名譽勳章(30日)")["source"] == "逐名稱修正"
    assert reward_type("特殊名譽勳章", terms=terms) == "成長與強化"
    terms.corrections[key] = dict(cleared=True)
    assert terms.classify("特殊名譽勳章")["fine"] == "稱號與勳章"
    terms.categories = ()
    assert terms.classify("特殊名譽勳章")["big"] == "貨幣與點數"
    assert reward_matches(dict(name="特殊名譽勳章"), "活動貨幣", terms=terms)
    terms.classes[key]["not_item"] = True
    assert not reward_matches(dict(name="特殊名譽勳章"), "特殊名譽勳章", terms=terms)
    assert terms.classify("未知獎勵")["source"] == "舊規則"
    assert reward_type("特殊名譽勳章") == "外觀與收藏"


def test_history_restore_clear_and_import_protection(summary_db):
    conn, *_ = summary_db
    apply_models(
        conn,
        [dict(name="壁爐(永久)", fine="其他", uncertain=True)],
        model="gemini-test",
        prompt_version="test",
    )
    save_category_term(conn, "壁爐", "家具", now=datetime.now(UTC))
    assert load_terms(conn).classify("壁爐")["fine"] == "家具"
    assert save_correction(conn, "壁爐", "便利道具") == 1
    assert load_terms(conn).classify("壁爐")["fine"] == "便利道具"
    assert save_correction(conn, "壁爐", cleared=True) == 2
    assert load_terms(conn).classify("壁爐")["fine"] == "家具"
    assert save_correction(conn, "壁爐", restore=1) == 3
    assert load_terms(conn).classify("壁爐")["fine"] == "便利道具"
    assert (
        conn.scalar(sa.select(sa.func.count()).select_from(m.reward_class_corrections))
        == 3
    )
    assert conn.scalar(sa.select(m.reward_class_models.c.fine)) == "其他"
    reimport(conn, HTML)
    assert conn.scalar(sa.select(m.reward_class_models.c.fine)) == "其他"
    assert (
        conn.scalar(sa.select(sa.func.count()).select_from(m.reward_class_corrections))
        == 3
    )


def test_migration_preserves_furniture_and_stops_on_unmapped_legacy_category(
    summary_db,
):
    conn, _, config, _ = summary_db
    command.downgrade(config, "0022_search_terms")
    save_category_term(conn, "床", "家具", now=datetime.now(UTC))
    command.upgrade(config, "head")
    assert conn.scalar(sa.select(m.search_category_terms.c.category)) == "家具"
    command.downgrade(config, "0022_search_terms")
    conn.execute(m.search_category_terms.update().values(category="帽子"))
    with pytest.raises(ValueError, match="帽子"):
        command.upgrade(config, "head")


def test_invalid_model_fine_is_uncertain_without_not_item(summary_db):
    conn, *_ = summary_db
    apply_models(
        conn,
        [dict(name="X", fine="invalid", not_item=True)],
        model="gemini-test",
        prompt_version="test",
    )
    result = load_terms(conn).classify("X")
    assert (
        result["source"] == "舊規則" and result["uncertain"] and not result["not_item"]
    )
    with pytest.raises(ValidationError):
        Batch.model_validate(
            dict(items=[dict(id="x", fine="invalid", not_item=False, uncertain=False)])
        )


def test_model_inputs_never_contain_gold_labels_and_missing_ids_are_uncertain():
    class Generator:
        def generate(self, messages, *, schema):
            assert "SECRET-GOLD" not in messages[1].content
            return Batch(items=[]), dict(actual_model="test", generation_attempts=[])

    rows = [dict(id="a", name="道具", fine="SECRET-GOLD", note="SECRET-GOLD")]
    results, trace = classify(Generator(), rows)
    assert results[0]["uncertain"] and results[0]["fine"] is None and trace["failed"]
    values = candidates([dict(name="道具(1個)"), dict(name="道具(30日)")])
    assert len(values) == 1
    assert len(FINE_CLASSES) == 23


def test_model_classes_drive_search_official_rows_and_not_item_exclusion(web):
    conn = web.conn
    insert_rewards(conn, ["特殊名譽勳章", "誤收系統標題"])
    apply_models(
        conn,
        [
            dict(name="特殊名譽勳章", fine="活動貨幣"),
            dict(name="誤收系統標題", fine="家具", not_item=True),
        ],
        model="gemini-test",
        prompt_version="test",
    )
    rows = search_catalog(conn, "特殊名譽勳章", now=NOW)
    assert any(r["reward"] and r["reward"]["type"] == "貨幣與點數" for r in rows)
    assert not any(r["reward"] for r in search_catalog(conn, "誤收系統標題", now=NOW))
    text = "獎勵 | 數量\n特殊名譽勳章 | 10\n誤收系統標題 | 1"
    conn.execute(
        m.original_blocks.update()
        .where(m.original_blocks.c.id == web.block)
        .values(text=text)
    )
    contexts = [{**web.context, "blocks": [dict(id=web.block, text=text)]}]
    assert [r["text"] for r in official_table_rows(conn, "活動貨幣", contexts)] == [
        "特殊名譽勳章 | 10"
    ]
    assert official_table_rows(conn, "家具", contexts) == []
    assert official_table_rows(conn, "外觀", contexts) == []
    assert official_table_rows(conn, "外觀有哪10種", contexts) == []
    assert official_table_rows(conn, "勳章", contexts) == []
    assert len(official_table_rows(conn, "特殊名譽勳章怎麼拿", contexts)) == 1
    from app.site_retrieval import catalog, keyword_methods

    methods = catalog(conn, NOW)[1]
    assert web.context["method_id"] not in {
        r["method_id"] for r in keyword_methods(conn, "外觀", methods)
    }
    assert not any(
        r["name"] in {"特殊名譽勳章", "誤收系統標題"}
        for r in unclassified_candidates(conn)
    )
