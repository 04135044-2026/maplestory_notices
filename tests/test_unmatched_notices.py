"""Saved unmatched notices and offline management never rewrite activity data."""

from datetime import timedelta

import pytest
import sqlalchemy as sa
from test_discovery import post
from test_discovery import web as web
from test_node_import import frozen_backup as frozen_backup
from test_node_import import imported as imported
from test_node_import import imported_store as imported_store
from test_official_http import bulletin

from app import models as m
from app.discovery import (
    classification,
    current_activities,
    record_import,
    related_matches,
)
from app.node_backup.html import fingerprint, review_blocks
from app.notice_jobs import batch_gate
from app.periods import FIXED_NOW
from app.unmatched_notices import activity_name, unmatched_view

URL = "https://maplestory.beanfun.com/bulletin?bid=84449"
TITLE = "新楓之谷《1210(四)神諭者戒指活動追加說明公告》"
HTML = "<p>【神諭者戒指】</p><p>活動獎勵更正，活動期間延長。</p>"
REAL_STRUCTURE_HTML = (
    "<p>親愛的冒險者：</p>"
    "<p>關於&lt;神諭者戒指活動&gt;，若上次2026年7月開放時，有領取過戒指，</p>"
    "<p>導致在本次2026年12月復刻會發生異常，</p>"
    "<p>請冒險者留意後續說明。</p>"
)


@pytest.mark.parametrize(
    "title",
    [
        "商城",
        "販售",
        "黃金蘋果",
        "皇家美容",
        "閃亮彗星",
        "福袋",
        "組合包",
        "制裁",
        "楓潮派對",
        "橘子週年慶",
        "臨時維護",
        "改版維護",
        "分段分流",
        "已知問題",
        "夢境收藏",
    ],
)
def test_shop_classification_keeps_priority_over_other_title_rules(title):
    assert classification(URL, title + "例行維護版本更新內容") == "related"
    assert classification("https://example.com/event", title) == "related"


@pytest.mark.parametrize(
    ("url", "title", "expected"),
    [
        (URL, "例行維護開機公告", "routine"),
        (URL, "版本更新內容", "version"),
        (URL, "改版資訊", "version"),
        (URL, "改版內容", "version"),
        (URL, TITLE, "related"),
        ("https://example.com/event", "新活動", "version"),
    ],
)
def test_non_shop_classification_is_unchanged(url, title, expected):
    assert classification(url, title) == expected


def test_related_title_matches_preserve_blocks_order_and_deduplicate():
    activities = [
        {"id": "block", "title": "神諭者戒指", "payload": {}},
        {"id": "title", "title": "另一個標題", "payload": {"page_title": "神諭者戒指"}},
        {"id": "same", "title": "神諭者戒指", "payload": {}},
    ]
    html = HTML + "<p>神諭者戒指問題修正。</p>"
    old = related_matches(html, activities)
    result = related_matches(html, activities, title=TITLE)
    assert len(old) == 2
    assert result == old
    activities.append({"id": "extra", "title": "標題限定", "payload": {}})
    result = related_matches(html, activities, title="標題限定活動追加說明公告")
    assert result[:-1] == old
    assert result[-1]["id"] == "title"
    assert result[-1]["activities"] == [{"id": "extra", "title": "標題限定"}]
    assert related_matches(HTML, activities[:1], title=TITLE) == related_matches(
        HTML, activities[:1]
    )


@pytest.mark.parametrize(
    ("title", "page_title", "expected"),
    [
        ("神諭者戒指", None, True),
        ("不同標題", "神諭者戒指", True),
        ("  神諭者 戒指\n", None, True),
        ("ＲＩＮＧ 戒指", None, True),
        ("神諭者", None, False),
        ("神諭者戒指組合包", None, False),
    ],
)
def test_related_title_requires_normalized_exact_name(title, page_title, expected):
    notice_title = "ring 戒指活動追加說明公告" if "ＲＩＮＧ" in title else TITLE
    activities = [{"id": "a", "title": title, "payload": {"page_title": page_title}}]
    matches = related_matches(REAL_STRUCTURE_HTML, activities, title=notice_title)
    assert bool(matches) is expected
    if expected:
        assert matches == [
            {
                "id": "title",
                "text": "\n".join(
                    b["text"] for _, b in review_blocks(REAL_STRUCTURE_HTML)[1]
                ),
                "activities": [{"id": "a", "title": title}],
            }
        ]


def test_related_title_lists_all_same_name_activities():
    activities = [
        {"id": str(i), "title": "神諭者戒指", "payload": {}} for i in range(2)
    ]
    result = related_matches(REAL_STRUCTURE_HTML, activities, title=TITLE)
    assert len(result) == 1
    assert [a["id"] for a in result[0]["activities"]] == ["0", "1"]


def test_real_structure_related_rematch_import_and_unchanged_rules(web):
    client, conn, _, http, _ = web
    http.responses = bulletin(TITLE, REAL_STRUCTURE_HTML)
    assert post(client, URL).status_code == 303
    nid = fingerprint(URL)[:24]

    def registry():
        return conn.scalar(
            sa.select(m.notice_registry.c.result).where(
                m.notice_registry.c.notice_id == nid
            )
        )

    original = registry()
    assert original["outcome"] == "unmatched"
    donor = current_activities(conn)[0]
    conn.execute(
        m.activities.update()
        .where(m.activities.c.id == donor["id"])
        .values(title="神諭者")
    )
    http.before_request = lambda: pytest.fail("Rematching must stay offline")
    assert action(client, nid, "rematch").status_code == 303
    assert registry()["outcome"] == "unmatched"
    conn.execute(
        m.activities.update()
        .where(m.activities.c.id == donor["id"])
        .values(title="神諭者戒指")
    )
    # An unchanged source is never recomputed, even after an activity was added.
    saved_html = conn.scalar(
        sa.select(m.source_snapshots.c.html)
        .join(
            m.notice_registry,
            m.notice_registry.c.snapshot_id == m.source_snapshots.c.id,
        )
        .where(m.notice_registry.c.notice_id == nid)
    )
    detail = {"title": TITLE, "html": bytes(saved_html).decode("utf-8")}
    record_import(conn, URL, FIXED_NOW + timedelta(hours=1), detail, None, None)
    assert registry() == original
    latest = conn.scalar(
        sa.select(m.notice_imports.c.result)
        .where(m.notice_imports.c.notice_id == nid)
        .order_by(m.notice_imports.c.attempt.desc())
        .limit(1)
    )
    assert latest["outcome"] == "unchanged"
    assert latest["rule_version"] == original["rule_version"]
    before = protected(conn)
    assert action(client, nid, "rematch").status_code == 303
    matched = registry()
    assert matched["outcome"] == "related"
    assert matched["matches"][0]["id"] == "title"
    assert protected(conn) == before
    for url, html in (
        (URL + "1", REAL_STRUCTURE_HTML),
        (URL, REAL_STRUCTURE_HTML + "<p>後續說明</p>"),
    ):
        new_id = record_import(
            conn,
            url,
            FIXED_NOW + timedelta(hours=2),
            {"title": TITLE, "html": html},
            None,
            None,
        )
        result = conn.scalar(
            sa.select(m.notice_registry.c.result).where(
                m.notice_registry.c.notice_id == new_id
            )
        )
        assert result["outcome"] == "related"
        assert result["matches"] == related_matches(
            html, current_activities(conn), title=TITLE
        )
        assert result["rule_version"] == original["rule_version"]


@pytest.mark.parametrize("kind", ["routine", "version"])
def test_title_matching_does_not_affect_routine_or_version(web, kind):
    _, conn, *_ = web
    title = "例行維護開機公告" if kind == "routine" else "版本更新內容"
    donor = current_activities(conn)[0]
    conn.execute(
        m.activities.update()
        .where(m.activities.c.id == donor["id"])
        .values(title=title)
    )
    nid = record_import(
        conn, URL, FIXED_NOW, {"title": title, "html": REAL_STRUCTURE_HTML}, None, None
    )
    assert conn.scalar(sa.select(m.notices.c.kind).where(m.notices.c.id == nid)) == kind
    result = conn.scalar(
        sa.select(m.notice_registry.c.result).where(
            m.notice_registry.c.notice_id == nid
        )
    )
    assert result["matches"] == []


@pytest.mark.parametrize(
    "title",
    ["【黃金蘋果】測試商品", "【夢境收藏】測試商品", "全伺服器分段分流維護公告"],
)
def test_shop_unmatched_is_saved_but_hidden(web, title):
    client, conn, *_ = web
    before = protected(conn)
    schema = conn.get_execution_options()["schema_translate_map"][None]

    def schema_state():
        return (
            sa.inspect(conn).get_table_names(schema=schema),
            conn.scalar(sa.text(f'SELECT version_num FROM "{schema}".alembic_version')),
        )

    schema_before = schema_state()
    nid = record_import(
        conn,
        URL,
        FIXED_NOW,
        {"title": title, "html": HTML},
        None,
        None,
    )
    assert nid not in {row["id"] for row in unmatched_view(conn)}
    entry = (
        conn.execute(
            sa.select(m.notice_registry).where(m.notice_registry.c.notice_id == nid)
        )
        .mappings()
        .one()
    )
    assert entry["result"]["ignored"] is True
    assert entry["result"]["ignored_by"] == "title_rule"
    assert (
        conn.scalar(
            sa.select(m.notice_imports.c.result).where(
                m.notice_imports.c.notice_id == nid
            )
        )
        == entry["result"]
    )
    page = client.get(f"/discover/{nid}")
    assert page.status_code == 200
    assert "依商城／維護標題規則自動忽略，原文仍保留。" in page.text
    assert "查看已保存原文" in page.text
    source = client.get(f"/discover/{nid}/original?snapshot={entry['snapshot_id']}")
    assert source.status_code == 200
    assert "活動獎勵更正，活動期間延長。" in source.text
    assert "取消忽略" in page.text
    assert (
        conn.scalar(
            sa.select(sa.func.count())
            .select_from(m.original_blocks)
            .where(m.original_blocks.c.snapshot_id == entry["snapshot_id"])
        )
        > 0
    )
    after = protected(conn)
    for name in before.keys() - {"source_snapshots", "original_blocks"}:
        assert before[name] == after[name]
    assert action(client, nid, "unignore").status_code == 303
    assert nid in {row["id"] for row in unmatched_view(conn)}
    assert schema_state() == schema_before


@pytest.mark.parametrize("operation", ["import", "rematch"])
@pytest.mark.parametrize("choice", [None, True, False, "legacy_false", "legacy_true"])
def test_shop_match_releases_only_automatic_ignore(web, operation, choice):
    client, conn, *_ = web
    title = "【皇家美容院】測試商品"
    donor = current_activities(conn)[0]
    html = f"<p>【{donor['title']}】</p><p>活動期間延長。</p>"
    conn.execute(
        m.activities.update()
        .where(m.activities.c.id == donor["id"])
        .values(title="未收錄名稱")
    )
    nid = record_import(
        conn, URL, FIXED_NOW, {"title": title, "html": html}, None, None
    )
    if isinstance(choice, bool):
        assert (
            action(client, nid, "ignore" if choice else "unignore").status_code == 303
        )
    elif isinstance(choice, str):
        previous = conn.scalar(
            sa.select(m.notice_registry.c.result).where(
                m.notice_registry.c.notice_id == nid
            )
        )
        previous.pop("ignored_by")
        previous["ignored"] = choice == "legacy_true"
        conn.execute(
            m.notice_registry.update()
            .where(m.notice_registry.c.notice_id == nid)
            .values(result=previous)
        )
    conn.execute(
        m.activities.update()
        .where(m.activities.c.id == donor["id"])
        .values(title=donor["title"])
    )
    if operation == "import":
        html += "<p>新增說明</p>"
        record_import(
            conn,
            URL,
            FIXED_NOW + timedelta(hours=7),
            {"title": title, "html": html},
            None,
            None,
        )
    else:
        assert action(client, nid, "rematch").status_code == 303
    result = conn.scalar(
        sa.select(m.notice_registry.c.result).where(
            m.notice_registry.c.notice_id == nid
        )
    )
    assert result["outcome"] == "related"
    assert result["matches"] == related_matches(
        html, current_activities(conn), title=title
    )
    if choice is None:
        assert "ignored" not in result and "ignored_by" not in result
    else:
        assert result["ignored"] is (choice is True or choice == "legacy_true")
        assert result.get("ignored_by") == (
            "maintainer" if isinstance(choice, bool) else None
        )


@pytest.mark.parametrize("ignored", [True, False])
def test_shop_maintainer_choice_survives_cooldown_imports_and_rematch(web, ignored):
    client, conn, _, http, _ = web
    title = "【夢境收藏】測試商品"
    nid = record_import(
        conn, URL, FIXED_NOW, {"title": title, "html": HTML}, None, None
    )
    assert action(client, nid, "ignore" if ignored else "unignore").status_code == 303
    if ignored:
        assert "這篇異動公告已忽略，原文仍保留。" in client.get(f"/discover/{nid}").text
    for html in (HTML, HTML + "<p>新增商品</p>"):
        http.responses = bulletin(title, html)
        # A source older than the six-hour cache must actually be fetched again.
        conn.execute(
            m.notice_registry.update()
            .where(m.notice_registry.c.notice_id == nid)
            .values(checked_at=FIXED_NOW - timedelta(hours=7))
        )
        calls = len(http.calls)
        assert post(client, URL).status_code == 303
        assert len(http.calls) > calls
        assert action(client, nid, "rematch").status_code == 303
        result = conn.scalar(
            sa.select(m.notice_registry.c.result).where(
                m.notice_registry.c.notice_id == nid
            )
        )
        assert result["ignored"] is ignored and result["ignored_by"] == "maintainer"
        assert (nid in {row["id"] for row in unmatched_view(conn)}) is not ignored


def test_non_shop_unmatched_remains_visible_without_ignore(web):
    nid = save_unmatched(web)
    _, conn, *_ = web
    result = conn.scalar(
        sa.select(m.notice_registry.c.result).where(
            m.notice_registry.c.notice_id == nid
        )
    )
    assert "ignored" not in result and "ignored_by" not in result
    assert nid in {row["id"] for row in unmatched_view(conn)}


@pytest.mark.parametrize("ignored", [None, True, False])
def test_unchanged_shop_source_applies_rule_only_without_old_choice(web, ignored):
    _, conn, *_ = web
    detail = {"title": "【黃金蘋果】測試商品", "html": HTML}
    nid = record_import(conn, URL, FIXED_NOW, detail, None, None)
    previous = conn.scalar(
        sa.select(m.notice_registry.c.result).where(
            m.notice_registry.c.notice_id == nid
        )
    )
    previous.pop("ignored_by")
    previous.pop("ignored")
    if ignored is not None:
        previous["ignored"] = ignored
    conn.execute(
        m.notice_registry.update()
        .where(m.notice_registry.c.notice_id == nid)
        .values(result=previous)
    )
    record_import(conn, URL, FIXED_NOW + timedelta(hours=7), detail, None, None)
    result = conn.scalar(
        sa.select(m.notice_registry.c.result).where(
            m.notice_registry.c.notice_id == nid
        )
    )
    latest = conn.scalar(
        sa.select(m.notice_imports.c.result)
        .where(m.notice_imports.c.notice_id == nid)
        .order_by(m.notice_imports.c.attempt.desc())
        .limit(1)
    )
    assert result["outcome"] == "unmatched" and latest["outcome"] == "unchanged"
    for value in (result, latest):
        assert value["ignored"] is (True if ignored is None else ignored)
        assert value.get("ignored_by") == ("title_rule" if ignored is None else None)


def save_unmatched(web):
    client, connection, _, http, _ = web
    http.responses = bulletin(TITLE, HTML)
    response = post(client, URL)
    assert response.status_code == 303
    return fingerprint(URL)[:24]


def action(client, nid, name, **kwargs):
    return client.post(
        f"/discover/{nid}/{name}",
        data={"action": name},
        follow_redirects=False,
        **kwargs,
    )


def protected(connection):
    return {
        table.name: [
            dict(r)
            for r in connection.execute(
                sa.select(table).order_by(*table.primary_key.columns)
            ).mappings()
        ]
        for table in (
            m.activities,
            m.activity_versions,
            m.methods,
            m.rewards,
            m.source_snapshots,
            m.original_blocks,
            m.split_versions,
            m.correction_versions,
            m.watches,
            m.model_calls,
        )
    }


def test_unmatched_is_saved_and_rematch_uses_saved_source_only(web):
    client, conn, _, http, _ = web
    nid = save_unmatched(web)
    entry = (
        conn.execute(
            sa.select(m.notice_registry).where(m.notice_registry.c.notice_id == nid)
        )
        .mappings()
        .one()
    )
    assert entry["snapshot_id"] and entry["result"]["outcome"] == "unmatched"
    assert any(row["id"] == nid for row in unmatched_view(conn))
    http.before_request = lambda: pytest.fail("Offline actions must not fetch HTTP")
    calls = list(http.calls)
    donor = conn.scalar(sa.select(m.activities.c.id).limit(1))
    conn.execute(
        m.activities.update()
        .where(m.activities.c.id == donor)
        .values(title="神諭者戒指")
    )
    before = protected(conn)
    assert action(client, nid, "rematch").status_code == 303
    result = conn.scalar(
        sa.select(m.notice_registry.c.result).where(
            m.notice_registry.c.notice_id == nid
        )
    )
    assert result["outcome"] == "related" and result["matches"]
    assert any(
        a["id"] == donor for match in result["matches"] for a in match["activities"]
    )
    history = list(
        conn.execute(
            sa.select(m.notice_imports)
            .where(m.notice_imports.c.notice_id == nid)
            .order_by(m.notice_imports.c.attempt)
        ).mappings()
    )
    assert [row["result"]["outcome"] for row in history] == ["unmatched", "related"]
    assert all(row["snapshot_id"] == entry["snapshot_id"] for row in history)
    assert not any(row["id"] == nid for row in unmatched_view(conn))
    assert protected(conn) == before and http.calls == calls


def test_ignore_is_reversible_and_survives_unchanged_and_changed_imports(web):
    from bs4 import BeautifulSoup

    from app.notice_jobs import discovery_view

    client, conn, _, http, _ = web
    nid = save_unmatched(web)
    before = protected(conn)
    entry = dict(
        conn.execute(
            sa.select(m.notice_registry).where(m.notice_registry.c.notice_id == nid)
        )
        .mappings()
        .one()
    )
    assert action(client, nid, "ignore").status_code == 303
    assert nid not in {row["id"] for row in discovery_view(conn, "related")["entries"]}
    detail = BeautifulSoup(client.get(f"/discover/{nid}").text, "html.parser")
    for name in ("unignore", "rematch"):
        assert detail.select_one(f'form[action="/discover/{nid}/{name}"]')
    assert client.get(f"/discover/{nid}/original").status_code == 200
    ignored = (
        conn.execute(
            sa.select(m.notice_registry).where(m.notice_registry.c.notice_id == nid)
        )
        .mappings()
        .one()
    )
    assert dict(ignored) == {
        **entry,
        "result": {**entry["result"], "ignored": True, "ignored_by": "maintainer"},
    }
    assert not any(row["id"] == nid for row in unmatched_view(conn))
    assert (
        conn.scalar(
            sa.select(sa.func.count())
            .select_from(m.notice_imports)
            .where(m.notice_imports.c.notice_id == nid)
        )
        == 1
    )
    assert protected(conn) == before
    for index, html in enumerate((HTML, HTML + "<p>追加內容。</p>")):
        record_import(
            conn,
            URL,
            FIXED_NOW + timedelta(hours=index + 1),
            {"title": TITLE, "html": html},
            None,
            None,
        )
        assert not any(row["id"] == nid for row in unmatched_view(conn))
    assert action(client, nid, "unignore").status_code == 303
    assert any(row["id"] == nid for row in unmatched_view(conn))
    assert nid in {row["id"] for row in discovery_view(conn, "related")["entries"]}
    soup = BeautifulSoup(client.get("/discover?kind=related").text, "html.parser")
    card = soup.select_one(f'.notice-entry a[href="/discover/{nid}"]').find_parent(
        "div"
    )
    assert card.select_one(".rule-split").get_text(strip=True) == "未找到對應異動"


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        (TITLE, "神諭者戒指"),
        ("1210(四)神諭者戒指活動追加說明公告", "神諭者戒指"),
        ("新楓之谷《１２１０（四）神諭者戒指活動更正公告》", "神諭者戒指"),
        (
            "新楓之谷《0826(三)迷惑的呼喚活動違規制裁公告》(0902 12:38更新)",
            "迷惑的呼喚活動違規制裁",
        ),
        ("《0909(三)V282改版後已知問題公告》(0911 15:47更新)", "V282改版後已知問題"),
        (
            "新楓之谷《1029(四) 全伺服器商城臨時維護公告》(10/29 16:20維護完畢)",
            "全伺服器商城臨時維護",
        ),
        ("《新楓之谷》2026楓潮派對", "2026楓潮派對"),
    ],
)
def test_activity_name_rules(title, expected):
    assert activity_name(title) == expected


def test_source_suggestions_use_current_version_and_routine_sources_latest_three(web):
    _, conn, *_ = web
    nid = save_unmatched(web)
    for index in range(4):
        record_import(
            conn,
            f"https://maplestory.beanfun.com/bulletin?bid={90000 + index}",
            FIXED_NOW,
            {
                "title": "1209 OVERDRIVE例行維護開機公告",
                "date": f"2026/12/{index + 1:02}",
                "html": f"<p>【神諭者戒指】NEW!</p><p>每日參加 {index} 次。</p>",
            },
            None,
            None,
        )
    row = next(row for row in unmatched_view(conn) if row["id"] == nid)
    assert len(row["sources"]) == 3
    assert [r["published_date"].day for r in row["sources"]] == [4, 3, 2]
    assert all("例行維護開機公告" in r["title"] for r in row["sources"])
    unknown = record_import(
        conn,
        URL + "0",
        FIXED_NOW,
        {"title": "1210(四)完全不存在活動追加說明公告", "html": "<p>未找到內容</p>"},
        None,
        None,
    )
    assert (
        next(row for row in unmatched_view(conn) if row["id"] == unknown)["sources"]
        == []
    )


@pytest.mark.parametrize("name", ["rematch", "ignore", "unignore"])
def test_actions_obey_busy_read_only_origin_and_form_guards(web, name):
    client, conn, _, _, app = web
    nid = save_unmatched(web)
    with batch_gate(conn.engine):
        assert action(client, nid, name).status_code == 409
    assert (
        action(
            client, nid, name, headers={"origin": "https://invalid.test"}
        ).status_code
        == 403
    )
    assert (
        client.post(f"/discover/{nid}/{name}", data={"action": "invalid"}).status_code
        == 422
    )
    app.state.read_only = True
    assert action(client, nid, name).status_code == 404
