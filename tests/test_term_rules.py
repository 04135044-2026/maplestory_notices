"""Issue 41 literal terminology, compared with the frozen legacy rules."""

import re

import pytest
import sqlalchemy as sa
from test_summary_apply import summary_db as summary_db

from app import models as m
from app.periods import FIXED_NOW
from app.search import search_catalog
from app.search_terms import (
    SearchTerms,
    contains_terms,
    normalize_name,
    normalize_search,
)
from app.term_defaults import BUILTIN_TERMS

# Historical oracle only; production matching must never execute these patterns.
LEGACY = {
    "附加": r"珍貴附加方塊$",
    "附加方塊": r"珍貴附加方塊$",
    "碎片": r"靈魂艾爾達碎片(?:\([^)]*\))?(?:交換券)?$",
    "靈魂": r"^靈魂艾爾達$",
    "大靈魂": r"^靈魂艾爾達$",
    "加速器": r"^vip加速器$",
    "3倍券": r"^經驗值3倍券\(30分(?:鐘)?\)$",
    "4倍券": r"^經驗值4倍券\(30分(?:鐘)?\)$",
    "285水": r"^真究極成長秘藥(?:\([^)]*\))?$",
    "260水": r"^真終極成長秘藥(?:\([^)]*\))?$",
    "249水": r"^極限成長秘藥(?:\([^)]*\))?$",
    "269水": r"^超越成長秘藥(?:\([^)]*\))?$",
    "桑拿": r"^vip桑那使用券$",
    "套服": r"服裝|套服",
}
NAMES = [
    "珍貴附加方塊",
    "卡勒馬珍貴附加方塊",
    "卡勒馬珍貴的附加方塊(1日)1個交換券",
    "卡勒馬珍貴附加方塊 (僅可使用在漆黑飾品)",
    "青銅附加方塊",
    "靈魂艾爾達碎片",
    "靈魂艾爾達碎片交換券",
    "靈魂艾爾達碎片(1個)交換券",
    "靈魂艾爾達碎片(30個)交換券",
    "靈魂艾爾達/靈魂艾爾達碎片選擇券(1/30)",
    "靈魂艾爾達",
    "微弱的靈魂艾爾達氣息(10)",
    "VIP加速器",
    "經驗值3倍券(30分鐘)",
    "經驗值4倍券(30分)",
    "真究極成長祕藥",
    "真終極成長秘藥",
    "極限成長秘藥",
    "超越成長秘藥",
    "VIP桑那使用券",
    "限定服裝交換券",
    "套服",
    "青銅方塊",
    "核心寶石(1個)交換券",
]


def insert_rewards(conn, names):
    version = conn.execute(sa.select(m.method_versions)).mappings().first()
    conn.execute(m.rewards.delete())
    conn.execute(
        m.rewards.insert(),
        [
            {
                "id": f"term-reward-{i}",
                "name": name,
                **{
                    k: version[k]
                    for k in (
                        "activity_id",
                        "activity_version_id",
                        "method_id",
                        "snapshot_id",
                    )
                },
                "search_context": {"order": i, "possible": False, "type": "其他"},
            }
            for i, name in enumerate(names)
        ],
    )


def test_all_fourteen_builtin_terms_against_fixed_names_in_maple_test(summary_db):
    conn, *_ = summary_db
    insert_rewards(conn, NAMES)
    assert len(BUILTIN_TERMS) == len(LEGACY) == 14
    expected_additions = {
        "附加": set(NAMES[2:4]),
        "附加方塊": set(NAMES[2:4]),
        "碎片": {NAMES[9]},
        "靈魂": {NAMES[9], NAMES[11]},
        "大靈魂": {NAMES[9], NAMES[11]},
    }
    for term, pattern in LEGACY.items():
        old = {name for name in NAMES if re.search(pattern, normalize_search(name))}
        new = {
            r["reward"]["name"]
            # Issue 56 makes 套服 a fine-category query when classes are loaded.
            # This historical alias oracle exercises the unloaded path for it.
            for r in search_catalog(
                conn,
                term,
                now=FIXED_NOW,
                terms=SearchTerms() if term == "套服" else None,
            )
            if r["reward"]
        }
        assert new == old | expected_additions.get(term, set()), term
        if term in ("附加", "碎片", "靈魂"):
            assert len(new) == {"附加": 4, "碎片": 5, "靈魂": 3}[term]
    assert [
        r["reward"]["name"]
        for r in search_catalog(conn, "核心寶石交換券", now=FIXED_NOW)
        if r["reward"]
    ] == ["核心寶石(1個)交換券"]


@pytest.mark.parametrize(
    "name",
    [
        "核心寶石(1個)交換券",
        "核心寶石（1個）交換券",
        " 核心　寶石交換券(1個) ",
        "核心（數量(1個)）寶石交換券",
    ],
)
def test_shared_normalization_removes_parentheses_anywhere(name):
    assert normalize_name(name) == "核心寶石交換券"
    assert contains_terms(name, ["核心寶石交換券"])


def test_literals_multiple_alternatives_exclusions_and_normalization():
    assert contains_terms(" ＶＩＰ（期限）神祕藥 ", ["vip神秘藥"])
    assert contains_terms(NAMES[9], ["靈魂艾爾達"], ["靈魂艾爾達碎片"])
    assert not contains_terms(NAMES[7], ["靈魂艾爾達"], ["靈魂艾爾達碎片"])
    assert contains_terms("禮物套服", ["服裝", "套服"])
    assert contains_terms("a.*b", [".*"])
    assert not contains_terms("acb", [".*"])
