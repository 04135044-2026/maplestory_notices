import json
from collections import Counter

import pytest
import sqlalchemy as sa
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient
from test_node_import import frozen_backup as frozen_backup
from test_node_import import imported as imported
from test_node_import import imported_store as imported_store

from app import models as m
from app.config import ROOT
from app.main import create_app, search_connection
from app.node_backup.html import fingerprint
from app.node_backup.rewards import activity_rewards
from app.periods import FIXED_NOW, database_state, period_text, reward_availability
from app.row_builder import append_periods
from app.search import search_catalog
from app.search_terms import REWARD_TYPES, SearchTerms, normalize_search, reward_matches
from app.term_defaults import BUILTIN_TERMS

GOLDEN = json.loads(
    (ROOT / "tests/fixtures/node_name_search.json").read_text(encoding="utf-8")
)
PARENT = "manual-7c98eaf8673a9121316c-method-044661d6fb2793291767"


def identity(row):
    reward = row["reward"]
    return [
        row["kind"],
        row["activity_id"],
        row["method_id"],
        fingerprint([reward["name"], reward["group"]]) if reward else None,
    ]


@pytest.mark.parametrize(
    ("query", "name"),
    [
        ("附加", "卡勒馬珍貴附加方塊"),
        ("附加方塊", "卡勒馬珍貴附加方塊"),
        ("碎片", "靈魂艾爾達碎片(30個)交換券"),
        ("靈魂", "靈魂艾爾達"),
        ("大靈魂", "靈魂艾爾達"),
        ("加速器", "VIP加速器"),
        ("3倍券", "經驗值3倍券(30分鐘)"),
        ("4倍券", "經驗值4倍券(30分)"),
        ("285水", "真究極成長祕藥"),
        ("260水", "真終極成長秘藥"),
        ("249水", "極限成長秘藥"),
        ("269水", "超越成長秘藥"),
        ("桑拿", "VIP桑那使用券"),
        ("點裝", "服裝選擇券"),
        ("套服", "套服"),
    ],
)
def test_builtin_reward_terms_and_appearance(query, name):
    assert reward_matches({"name": name}, query)


def test_normalization_and_explicit_category():
    assert normalize_search(" 露西妲 的 神祕　ＶＩＰ ") == "露希妲的神秘vip"
    assert normalize_search("\ufeff 核心\u3000寶石") == "核心寶石"
    assert normalize_search("a\x85b") == "a\x85b"  # ECMAScript does not strip NEL.
    assert reward_matches({"name": "一點都不暈", "category": "椅子"}, "椅子")
    assert not reward_matches({"name": "靈魂艾爾達碎片"}, "大靈魂")


def test_ported_node_reward_upgrade_preserves_quantity_category_and_condition():
    sources = [
        {
            "id": "table",
            "text": "可能獲得的獎勵",
            "rows": [["分類", "獎勵", "數量"], ["椅子", "一點都不暈", "3"]],
        },
        {"id": "bonus", "text": "獲得道具後，可追加領取「一點都不暈」。"},
    ]
    item = {"sources": sources, "local": [], "template": "manual", "images": []}
    method = {"sourceIds": ["table", "bonus"], "sharedSourceIds": []}
    [reward] = activity_rewards(item, method, {})
    assert reward["quantity"] == "3" and reward["category"] == "椅子"
    assert reward["condition"] == "獲得道具後"
    assert reward["type"] == REWARD_TYPES[0] and reward["possible"] is True


def test_deferred_claims_and_precision():
    periods = {
        "participation": {
            "source": {"text": "活動日期：2026/10/21 ~ 12/01"},
            "start": {"date": "2026-10-21", "exact": 1792512000000},
            "end": {"date": "2026-12-01", "exact": 1796054400000},
        },
        "claim": {},
        "opening": {},
    }
    assert reward_availability(periods, FIXED_NOW) == "participation"
    assert reward_availability({**periods, "deferredClaim": True}, FIXED_NOW) is None
    text = period_text(
        {
            "source": {"text": "10/20 ~ 10/22"},
            "end": {"date": "2026-10-22", "exact": None},
        }
    )
    assert text == "2026/10/22（時刻未載明）"


@pytest.mark.database
def test_node_golden_result_sets_and_relative_order(imported):
    connection, backup, _ = imported
    assert backup.sha256 == GOLDEN["backup_sha256"]
    exceptions = [entry["identity"] for entry in GOLDEN["exceptions"]]
    recurrence_cases = json.loads(
        (ROOT / "tests/fixtures/recurrence78_search.json").read_text(encoding="utf-8")
    )
    targets = {"agent-c206bf909997ea0c51d26569", "agent-203ebf2181e519b97a55b6d2"}

    def updated(values, positions):
        result = [r for r in values if r[1] not in targets]
        for index, row in positions:
            assert row[1] in targets
            result.insert(index, row)
        return result

    assert len(exceptions) == 2
    assert all(e["reason"] == "missing_model" for e in GOLDEN["exceptions"])
    for case in GOLDEN["cases"]:
        # Issue 42 E intentionally replaces Node's appearance alias/types;
        # their new contract is tested separately below, keeping this fixture frozen.
        # Issue 41 replaces the regex aliases with literal terminology;
        # fixed-name old/new comparison is covered by test_term_rules.
        if case["query"] in {"點裝", *(t[0] for t in BUILTIN_TERMS)} or case[
            "type"
        ] in {
            REWARD_TYPES[0],
            REWARD_TYPES[-1],
        }:
            continue
        rows = search_catalog(
            connection,
            case["query"],
            case["status"],
            case["type"],
            now=FIXED_NOW,
            supplement_notice=False,
            terms=SearchTerms(),
        )
        actual = [identity(row) for row in rows]
        expected = [row for row in case["all"] if row not in exceptions]
        # The owner suppression rule is retained when searching all time states.
        if case["query"]:
            reward_activities = {r[1] for r in expected if r[0] == "reward"}
            reward_methods = {r[2] for r in expected if r[0] == "reward"}
            expected = [
                r
                for r in expected
                if r[0] == "reward"
                or (
                    r[2] not in reward_methods
                    if r[2]
                    else r[1] not in reward_activities
                )
            ]
        revised = next(
            c
            for c in recurrence_cases
            if all(c[k] == case[k] for k in ("query", "status", "type"))
        )
        expected = updated(expected, revised["all"])
        # Only the two issue 78 targets have revised positions or status membership.
        assert Counter(map(tuple, actual)) == Counter(map(tuple, expected)), case
        assert [r for r in actual if r[2] != PARENT] == [
            r for r in expected if r[2] != PARENT
        ], case
        available = [
            r for r in case["available"] if r not in exceptions and r[2] != PARENT
        ]
        available = updated(available, revised["available"])
        assert [r for r in actual if r in available] == available, case


@pytest.mark.database
def test_appearance_alias_and_type_filters_are_disjoint(imported):
    connection, *_ = imported
    options = dict(now=FIXED_NOW, supplement_notice=False)
    groups = []
    for kind in REWARD_TYPES:
        found = search_catalog(connection, reward_type=kind, **options)
        assert all(r["reward"]["type"] == kind for r in found)
        groups.append({tuple(identity(r)) for r in found})
    assert all(groups)
    assert sum(map(len, groups)) == len(set.union(*groups))
    appearance = groups[0]
    for query in ("外觀",):
        found = search_catalog(connection, query, **options)
        assert {tuple(identity(r)) for r in found if r["reward"]} == appearance
    # The frozen Node comparison deliberately runs without loaded classes.
    legacy = search_catalog(connection, "點裝", terms=SearchTerms(), **options)
    assert {tuple(identity(r)) for r in legacy if r["reward"]} == appearance


@pytest.mark.database
def test_search_is_select_only_and_returns_current_versions(imported, monkeypatch):
    connection, backup, _ = imported
    import app.corrections
    from app.node_backup.backup import Backup

    def deny(*args, **kwargs):
        raise AssertionError("Search must not read backups or write corrections")

    monkeypatch.setattr(Backup, "read", deny)
    monkeypatch.setattr(app.corrections, "append_version", deny)
    statements = []

    def record(conn, cursor, statement, parameters, context, executemany):
        assert statement.lstrip().upper().startswith("SELECT"), statement
        statements.append(statement)

    sa.event.listen(connection, "before_cursor_execute", record)
    try:
        rows = search_catalog(connection, "椅子", now=FIXED_NOW)
        # Slot snapshot adds two existence checks and two reference/history reads.
        # Empty image reviews add availability and latest-version reads.
        assert rows and len(statements) == 17
    finally:
        sa.event.remove(connection, "before_cursor_execute", record)
    for row in rows:
        assert row["state"] == database_state(
            connection, row["activity_id"], FIXED_NOW, row["method_id"]
        )
    # Decision 1: ended activities remain searchable and carry their end date.
    history = search_catalog(connection, "社團博覽會", now=FIXED_NOW)
    ended = [r for r in history if r["state"] == "已結束"]
    assert ended and all(r["end_date"] for r in ended)
    assert history[-1]["state"] == "已結束"
    old = dict(connection.execute(sa.select(m.rewards)).mappings().first())
    old_version = dict(
        connection.execute(
            sa.select(m.activity_versions).where(
                m.activity_versions.c.id == old["activity_version_id"]
            )
        )
        .mappings()
        .one()
    )
    old_version.update(id="historical-search-version", result_fingerprint="old-result")
    connection.execute(m.activity_versions.insert().values(old_version))
    connection.execute(
        m.method_versions.insert().values(
            method_id=old["method_id"],
            activity_version_id=old_version["id"],
            activity_id=old["activity_id"],
            snapshot_id=old["snapshot_id"],
        )
    )
    old.update(
        id="historical-search-reward",
        activity_version_id=old_version["id"],
        source_id=None,
        name="HistoricalOnlySearchToken",
    )
    connection.execute(m.rewards.insert().values(old))
    assert search_catalog(connection, "HistoricalOnlySearchToken", now=FIXED_NOW) == []


@pytest.mark.database
def test_api_html_filters_and_length_limit_share_results(imported, settings):
    connection, *_ = imported
    app = create_app(settings, clock=lambda: FIXED_NOW)
    app.dependency_overrides[search_connection] = lambda: connection
    with TestClient(app) as client:
        response = client.get("/api/search", params={"q": "椅子"})
        assert response.status_code == 200
        rows = response.json()["results"]
        page = client.get("/", params={"q": "椅子"})
        assert page.status_code == 200
        assert all(r["reward"]["name"] in page.text for r in rows)
        assert 'class="home-filters"' in page.text and 'name="type"' in page.text
        history = client.get("/", params={"q": "社團博覽會"})
        assert 'class="ended"' in history.text and "結束日期" in history.text
        assert "可能獎勵" in page.text
        assert "用 Agent 搜尋" not in page.text and "<img" not in page.text
        assert "/note?" not in page.text
        assert (
            response.json()
            == client.get(
                "/api/search",
                params={"q": "椅子", "status": "invalid", "type": "invalid"},
            ).json()
        )
        filtered = client.get(
            "/api/search",
            params={"q": "椅子", "type": REWARD_TYPES[0]},
        ).json()["results"]
        assert filtered and all(
            r["reward"]["type"] == REWARD_TYPES[0] for r in filtered
        )
        ended = client.get(
            "/api/search", params={"q": "社團博覽會", "status": "已結束"}
        ).json()["results"]
        assert ended and all(r["state"] == "已結束" for r in ended)
        home = client.get("/api/search").json()["results"]
        assert len(home) == 75 and all(r["kind"] == "activity" for r in home)
        assert (
            client.get("/api/search", params={"q": "\ufeff \u3000"}).json()["results"]
            == home
        )
        empty = client.get("/", params={"q": "NoSuchSearchToken"})
        assert "找不到符合的活動" in empty.text and "目前可領取" not in empty.text
        assert client.get("/api/search", params={"q": "a" * 500}).status_code == 200
        assert client.get("/api/search", params={"q": "a" * 501}).status_code == 422
        assert client.get("/", params={"q": "a" * 501}).status_code == 422
        assert client.get(rows[0]["url"].split("#")[0]).status_code == 200


@pytest.mark.database
def test_needs_reanalysis_names_and_escaped_html(imported, settings):
    connection, *_ = imported
    activity = connection.execute(sa.select(m.activities)).mappings().first()
    title = '<script>alert("x")</script> ReviewSearchToken'
    connection.execute(
        m.activities.update()
        .where(m.activities.c.id == activity["id"])
        .values(title=title, needs_reanalysis=True)
    )
    app = create_app(settings, clock=lambda: FIXED_NOW)
    app.dependency_overrides[search_connection] = lambda: connection
    with TestClient(app) as client:
        page = client.get("/", params={"q": "ReviewSearchToken"})
        assert "需重新整理" in page.text
        assert "&lt;script&gt;" in page.text and "<script>" not in page.text


def test_oversized_query_does_not_access_database(settings, monkeypatch):
    app = create_app(settings)

    def deny(*args, **kwargs):
        raise AssertionError("Oversized query reached search")

    monkeypatch.setattr("app.main.search_catalog", deny)
    with TestClient(app) as client:
        assert client.get("/api/search", params={"q": "x" * 501}).status_code == 422
    with pytest.raises(ValueError, match="500"):
        search_catalog(None, "x" * 501, now=FIXED_NOW)


def seed_search_case(connection, suffix, title, method_title, periods, rewards):
    from app.watch import watch_key

    aid, mid, sid, vid = (
        "search-case-" + suffix + ending
        for ending in ("", "-method", "-snapshot", "-version")
    )
    source_fp = fingerprint([aid, "source"])
    result_fp = fingerprint([aid, "result"])
    connection.execute(
        m.notices.insert().values(
            id=aid, url="https://example.test/" + aid, title="驗收公告", kind="version"
        )
    )
    connection.execute(
        m.source_snapshots.insert().values(
            id=sid,
            notice_id=aid,
            filename="synthetic.html",
            sha256=source_fp,
            html=b"<main>Synthetic</main>",
        )
    )
    connection.execute(
        m.activities.insert().values(
            id=aid,
            notice_id=aid,
            snapshot_id=sid,
            title=title,
            catalog_order=100,
            needs_reanalysis=False,
            source_fingerprint=source_fp,
            result_fingerprint=result_fp,
        )
    )
    connection.execute(
        m.activity_versions.insert().values(
            id=vid,
            activity_id=aid,
            snapshot_id=sid,
            source_fingerprint=source_fp,
            result_fingerprint=result_fp,
            payload={"method_ids": [mid], "page_title": "驗收公告"},
            watch_context=[
                {
                    "id": aid,
                    "kind": "activity",
                    "label": title,
                    "version": source_fp,
                    "url": "/activities/" + aid,
                },
                *[
                    {
                        "id": watch_key(aid, mid, r["name"], r.get("group")),
                        "kind": "reward",
                        "label": r["name"],
                        "version": source_fp,
                        "url": "/activities/" + aid + "#" + mid,
                    }
                    for r in rewards
                ],
            ],
        )
    )
    connection.execute(
        m.methods.insert().values(id=mid, activity_id=aid, title=method_title)
    )
    connection.execute(
        m.method_versions.insert().values(
            method_id=mid, activity_version_id=vid, activity_id=aid, snapshot_id=sid
        )
    )

    def put(table, record):
        connection.execute(table.insert().values(record))

    for target in (None, mid):
        append_periods(put, aid, sid, vid, {}, periods, target)
    for index, reward in enumerate(rewards):
        connection.execute(
            m.rewards.insert().values(
                id=mid + "-reward-" + str(index),
                activity_version_id=vid,
                method_id=mid,
                activity_id=aid,
                snapshot_id=sid,
                source_id=None,
                name=reward["name"],
                quantity=reward.get("quantity"),
                category=reward.get("category"),
                group_name=reward.get("group"),
                condition=reward.get("condition"),
                search_context={
                    "order": index,
                    "type": reward.get("type", REWARD_TYPES[1]),
                    "possible": reward.get("possible", False),
                },
            )
        )
    return aid, mid


def case_periods(start="2026-10-21", end="2026-12-01", **extra):
    return {
        "participation": {
            "source": {"id": "date", "text": f"活動日期：{start} ~ {end}"},
            "start": {"date": start, "exact": None},
            "end": {"date": end, "exact": None},
        },
        "claim": {},
        "opening": {},
        "effect": {},
        **extra,
    }


@pytest.mark.database
def test_reward_context_uses_current_method_count_and_single_classification(
    imported, settings
):
    connection, *_ = imported
    single, single_mid = seed_search_case(
        connection,
        "ui-single",
        "三眼章魚直火燒烤",
        "累積分數",
        case_periods(end="2026-10-25"),
        [
            {
                "name": "UI驗收椅子",
                "quantity": "5",
                "category": "椅子",
                "type": REWARD_TYPES[0],
                "group": "Lv259以下",
                "possible": True,
                "condition": "達成分數",
            }
        ],
    )
    multi, multi_mid = seed_search_case(
        connection,
        "ui-multi",
        "派對樂園",
        "派對競技場",
        case_periods(),
        [{"name": "UI驗收寶石", "quantity": "1"}],
    )
    # A retained historical method and a non-method payload ID must not count.
    connection.execute(
        m.methods.insert().values(
            id=single_mid + "-old", activity_id=single, title="舊方法"
        )
    )
    version = (
        connection.execute(
            sa.select(m.activity_versions).where(
                m.activity_versions.c.activity_id == multi
            )
        )
        .mappings()
        .one()
    )
    second_mid = multi_mid + "-second"
    connection.execute(
        m.methods.insert().values(id=second_mid, activity_id=multi, title="第二方法")
    )
    connection.execute(
        m.method_versions.insert().values(
            method_id=second_mid,
            activity_version_id=version["id"],
            activity_id=multi,
            snapshot_id=version["snapshot_id"],
        )
    )
    connection.execute(
        m.activity_versions.update()
        .where(m.activity_versions.c.id == version["id"])
        .values(
            payload={
                **version["payload"],
                "method_ids": [multi_mid, "shared-condition-only", second_mid],
            }
        )
    )
    append_periods(
        lambda table, row: connection.execute(table.insert().values(row)),
        multi,
        version["snapshot_id"],
        version["id"],
        {},
        case_periods(),
        second_mid,
    )
    app = create_app(settings, clock=lambda: FIXED_NOW)
    app.dependency_overrides[search_connection] = lambda: connection
    with TestClient(app) as client:
        rows = client.get("/api/search", params={"q": "UI驗收"}).json()["results"]
        single_row = next(r for r in rows if r["activity_id"] == single)
        multi_row = next(r for r in rows if r["activity_id"] == multi)
        assert single_row["method_count"] == 1 and multi_row["method_count"] == 2
        assert single_row["method_title"] == "累積分數"
        assert single_row["reward"]["type"] == REWARD_TYPES[0]
        assert {
            "name",
            "quantity",
            "type",
            "category",
            "group",
            "condition",
            "possible",
        } <= single_row["reward"].keys()
        assert (
            single_row["expiring_soon"] is True and multi_row["expiring_soon"] is False
        )
        assert single_row["state"] == multi_row["state"] == "進行中"
        html = BeautifulSoup(
            client.get("/", params={"q": "UI驗收"}).text, "html.parser"
        )
    cards = {card.parent["href"]: card for card in html.select("article")}
    one, many = cards[single_row["url"]], cards[multi_row["url"]]
    assert (
        one.select_one(".reward-context").get_text(strip=True)
        == "三眼章魚直火燒烤 · 椅子 · Lv259以下 · 可能獎勵"
    )
    assert (
        many.select_one(".reward-context").get_text(strip=True)
        == "派對樂園 › 派對競技場 · 成長與強化"
    )
    assert one.select_one(".state-badge").get_text(strip=True) == "即將到期 · 進行中"
    assert many.select_one(".state-badge").get_text(strip=True) == "進行中"
    assert (
        "result-state"
        in one.select_one(".reward-context").find_next_sibling("p")["class"]
    )


@pytest.mark.database
def test_each_rendered_placeholder_example_has_frozen_snapshot_results(
    imported, settings
):
    connection, *_ = imported
    app = create_app(settings, clock=lambda: FIXED_NOW)
    app.dependency_overrides[search_connection] = lambda: connection
    with TestClient(app) as client:
        placeholder = BeautifulSoup(client.get("/").text, "html.parser").select_one(
            'input[name="q"]'
        )["placeholder"]
    assert "285水" not in placeholder
    examples = placeholder.removeprefix("例如：").split("、")
    assert examples
    for example in examples:
        assert search_catalog(connection, example, now=FIXED_NOW), example


@pytest.mark.database
def test_ported_node_expired_shops_categories_and_possible_rewards(imported):
    connection, *_ = imported
    live, _ = seed_search_case(
        connection, "shop-live", "現正開放的活動", "驗收兌換商店", case_periods(), []
    )
    old, _ = seed_search_case(
        connection,
        "shop-old",
        "楓之谷學院驗收",
        "驗收已過期商店",
        case_periods("2026-09-09", "2026-10-20"),
        [],
    )
    rows = [
        r
        for r in search_catalog(connection, "驗收", now=FIXED_NOW)
        if r["activity_id"] in {live, old}
    ]
    # Decision 1 replaces Node's expired-shop exclusion with a dated final card.
    assert [r["activity_id"] for r in rows] == [live, old]
    assert rows[-1]["state"] == "已結束" and rows[-1]["end_date"] == "2026-10-20"
    chair, _ = seed_search_case(
        connection,
        "chair",
        "甩頭冠軍驗收",
        "累積分數",
        case_periods(),
        [
            {
                "name": "一點都不暈",
                "category": "椅子",
                "type": REWARD_TYPES[0],
                "possible": True,
                "condition": "累積分數後追加領取",
            }
        ],
    )
    matched = [
        r
        for r in search_catalog(connection, "椅子", now=FIXED_NOW)
        if r["activity_id"] == chair
    ]
    assert len(matched) == 1 and matched[0]["reward"]["possible"] is True
    assert matched[0]["reward"]["condition"] == "累積分數後追加領取"


@pytest.mark.database
def test_ported_node_method_ownership_groups_and_deferred_claims(imported):
    connection, *_ = imported
    live, mid = seed_search_case(
        connection,
        "live",
        "目前活動驗收",
        "燃燒之城應援驗收",
        case_periods(),
        [
            {"name": "核心寶石驗收", "quantity": "5", "group": "Lv259以下"},
            {"name": "靈魂艾爾達碎片驗收", "quantity": "1", "group": "Lv260以上"},
        ],
    )
    old, _ = seed_search_case(
        connection,
        "old",
        "搖滾音樂節演出驗收",
        "歷史方法",
        case_periods("2026-09-09", "2026-10-20"),
        [{"name": "燃燒之城驗收"}],
    )
    entries = search_catalog(connection, "燃燒之城", now=FIXED_NOW)
    assert any(r["method_id"] == mid and r["kind"] == "method" for r in entries)
    assert any(r["activity_id"] == old and r["kind"] == "reward" for r in entries)
    live_rewards = [
        r
        for r in search_catalog(connection, "核心寶石驗收", now=FIXED_NOW)
        if r["activity_id"] == live
    ]
    assert live_rewards[0]["reward"]["group"] == "Lv259以下"
    assert live_rewards[0]["reward"]["quantity"] == "5"
    assert live_rewards[0]["availability"] == "participation"
    deferred, _ = seed_search_case(
        connection,
        "deferred",
        "等結算的活動驗收",
        "排名發獎驗收",
        case_periods(deferredClaim=True),
        [{"name": "核心寶石驗收"}],
    )
    later = [
        r
        for r in search_catalog(connection, "核心寶石驗收", now=FIXED_NOW)
        if r["activity_id"] == deferred
    ]
    # Decision 1 includes deferred awards but must not label them claimable now.
    assert later and later[0]["availability"] is None
