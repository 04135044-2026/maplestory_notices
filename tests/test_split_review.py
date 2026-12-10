"""Review regressions: agent-only bases and selective summary preservation."""

import hashlib
import json
from copy import deepcopy
from pathlib import Path
from urllib.parse import urlsplit

import pytest
import sqlalchemy as sa
from bs4 import BeautifulSoup
from test_discovery import web as web
from test_manual_splits import history, save
from test_node_import import changed_backup
from test_node_import import frozen_backup as frozen_backup
from test_node_import import imported as imported
from test_node_import import imported_store as imported_store

from app import models as m
from app.import_node import import_backup
from app.manual_splits import reapply_splits, split_view
from app.periods import FIXED_NOW
from app.split_projection import current_rows


@pytest.mark.database
@pytest.mark.parametrize(
    "nid", ["04d953778ec882e728f63a6b", "718f1389679bbf00245aebc0"]
)
def test_primary_and_challenger_anchors_prioritize_method_content(web, nid):
    client, conn, _, _, _ = web
    sid = current_rows(conn, nid)[0]["snapshot_id"]
    conn.execute(
        m.notice_registry.insert().values(
            notice_id=nid,
            snapshot_id=sid,
            checked_at=FIXED_NOW,
            attempts=1,
            result={"outcome": "split", "activities": [], "matches": []},
        )
    )
    view = split_view(conn, nid)
    page = BeautifulSoup(client.get(f"/discover/{nid}/split").text, "html.parser")
    assert len(view["editor_data"]) == 14
    anchors = []
    for editor in view["editor_data"]:
        role = "own" if editor["own"] else "shared"
        selected = set(editor[role])
        boxes = [
            c for c in page.select(f'input[name="{role}"]') if c["value"] in selected
        ]
        href = page.select_one(f'a[data-method="{editor["id"]}"]')["href"]
        anchor = urlsplit(href).fragment
        assert boxes and anchor == boxes[0]["value"]
        anchors.append(anchor)
    assert set(anchors) != {"B2"}
    assert any(
        e["own"] and view["edit_anchors"][e["id"]] != "B2" for e in view["editor_data"]
    )


@pytest.mark.database
def test_primary_block_roles_checkbox_labels_and_edit_anchors(web):
    client, conn, _, _, _ = web
    nid = "04d953778ec882e728f63a6b"
    sid = current_rows(conn, nid)[0]["snapshot_id"]
    conn.execute(
        m.notice_registry.insert().values(
            notice_id=nid,
            snapshot_id=sid,
            checked_at=FIXED_NOW,
            attempts=1,
            result={"outcome": "split", "activities": [], "matches": []},
        )
    )
    view = split_view(conn, nid)
    page = BeautifulSoup(client.get(f"/discover/{nid}/split").text, "html.parser")
    b2 = page.select_one("#B2")
    usage = view["used"]["B2"]
    assert b2.select_one(".block-use > p").get_text() == (
        "方法內容：" + ("、".join(usage["own"]) if usage["own"] else "（無）")
    )
    details = b2.select_one(".block-use > details")
    assert (
        details.select_one("summary").get_text()
        == f"共用條件：{len(usage['shared'])} 個方法"
    )
    assert not details.has_attr("open")
    assert [li.get_text() for li in details.select("li")] == usage["shared"]
    assert len(usage["shared"]) == 14
    parents = {a["id"]: a["title"] for a in view["items"]}
    participate = [e for e in view["editor_data"] if e["title"] == "參與方式"]
    assert len(participate) > 1
    for editor in participate:
        assert f"參與方式（{parents[editor['parent']]}）" in usage["shared"]
    for editor in view["editor_data"]:
        selected = set(editor["own"] or editor["shared"])
        first = next(
            (b["id"] for b in view["document"]["blocks"] if b["id"] in selected), ""
        )
        href = page.select_one(f'a[data-method="{editor["id"]}"]')["href"]
        assert href == f"/discover/{nid}/split?method={editor['id']}" + (
            f"#{first}" if first else ""
        )
    editor = participate[0]
    href = page.select_one(f'a[data-method="{editor["id"]}"]')["href"]
    response = client.get(href)
    edited = BeautifulSoup(response.text, "html.parser")
    checked = edited.select('input[type="checkbox"][checked]')
    # Fragments are handled by the browser, never sent in the HTTP request.
    assert checked and urlsplit(href).fragment == checked[0]["value"]
    for block in page.select("[data-block]"):
        labels = block.select(".block-choices > label")
        assert len(labels) == 2
        assert [label.get_text() for label in labels] == ["方法內容", "共用條件"]
        assert all(
            label.select_one('input[type="checkbox"][form="split-editor"]') is not None
            for label in labels
        )
        if block["id"] not in view["used"]:
            assert block.select_one(".block-use") is None


@pytest.mark.database
@pytest.mark.parametrize("profile", ["primary", "manual"])
def test_current_summary_hints_and_shared_only_form(web, profile):
    client, conn, _, _, _ = web
    if profile == "primary":
        nid = "04d953778ec882e728f63a6b"
        sid = current_rows(conn, nid)[0]["snapshot_id"]
        conn.execute(
            m.notice_registry.insert().values(
                notice_id=nid,
                snapshot_id=sid,
                checked_at=FIXED_NOW,
                attempts=1,
                result={"outcome": "split", "activities": [], "matches": []},
            )
        )
    else:
        nid = conn.scalar(
            sa.select(m.activities.c.notice_id)
            .join(m.facts, m.facts.c.activity_id == m.activities.c.id)
            .where(m.activities.c.id.like("manual-%"))
            .order_by(m.activities.c.id)
            .limit(1)
        )
    view = split_view(conn, nid)
    before = state(conn, nid)
    editor = next(
        e
        for e in view["editor_data"]
        if before.get(e["parent"], {}).get("facts", {}).get(e["id"])
    )
    count = len(before[editor["parent"]]["facts"][editor["id"]])
    condition = "儲存後" if profile == "primary" else "改變名稱或勾選的區塊後儲存，"
    expected = (
        f"這個方法目前有 {count} 條摘要。{condition}摘要會移除，"
        "需要重新產生並套用摘要後才會恢復。"
    )
    assert editor["summary_warning"] == expected
    page = BeautifulSoup(
        client.get(f"/discover/{nid}/split?method={editor['id']}").text, "html.parser"
    )
    assert page.select_one("#summary-warning").get_text() == expected
    assert not page.select_one("#summary-warning").has_attr("hidden")
    assert json.loads(page.select_one("#split-data").string) == view["editor_data"]
    empty = next(e for e in view["editor_data"] if not e["summary_warning"])
    page = BeautifulSoup(
        client.get(f"/discover/{nid}/split?method={empty['id']}").text, "html.parser"
    )
    assert page.select_one("#summary-warning").has_attr("hidden")
    if profile == "manual":
        # Old-version facts remain in history, but must not trigger a current hint.
        assert (
            save(
                client,
                nid,
                target=editor["id"],
                parent=editor["parent"],
                method="改名後沒有摘要",
                own=editor["own"],
                shared=editor["shared"],
            ).status_code
            == 303
        )
        assert (
            conn.scalar(
                sa.select(sa.func.count())
                .select_from(m.facts)
                .where(m.facts.c.method_id == editor["id"])
            )
            == count
        )
        after = split_view(conn, nid, method=editor["id"])
        assert after["summary_warning"] == ""
        return
    shared = next(e for e in view["editor_data"] if not e["own"] and e["shared"])
    assert shared["title"] == "參與方式"
    page = BeautifulSoup(
        client.get(f"/discover/{nid}/split?method={shared['id']}").text, "html.parser"
    )
    hint = page.select_one("#shared-only-warning")
    assert not hint.has_attr("hidden")
    assert hint.get_text() == "這個方法原本只有共用條件，儲存前至少要勾選一個方法內容。"
    selected = [c["value"] for c in page.select('input[name="shared"][checked]')]
    response = save(
        client,
        nid,
        target=shared["id"],
        parent=shared["parent"],
        method=shared["title"],
        own=[],
        shared=selected,
    )
    assert response.status_code == 422 and "未勾選任何方法內容。" in response.text
    error_page = BeautifulSoup(response.text, "html.parser")
    assert [
        c["value"] for c in error_page.select('input[name="shared"][checked]')
    ] == selected
    assert not error_page.select_one("#shared-only-warning").has_attr("hidden")
    assert state(conn, nid) == before
    # A historical split and stale source both suppress hints despite current facts.
    version = conn.scalar(
        m.split_versions.insert()
        .values(
            notice_id=nid,
            snapshot_id=sid,
            fingerprint=view["current_fingerprint"],
            entries=[],
            action="add",
            created_at=FIXED_NOW,
        )
        .returning(m.split_versions.c.id)
    )
    historical = split_view(conn, nid, version=str(version), method=editor["id"])
    assert historical["summary_warning"] == ""
    assert all(not e["summary_warning"] for e in historical["editor_data"])
    snapshot = dict(
        conn.execute(
            sa.select(m.source_snapshots).where(m.source_snapshots.c.id == sid)
        )
        .mappings()
        .one()
    )
    snapshot.update(id=sid + "-hint-update", filename="hint-update.html")
    conn.execute(m.source_snapshots.insert().values(**snapshot))
    conn.execute(
        m.notice_registry.update()
        .where(m.notice_registry.c.notice_id == nid)
        .values(snapshot_id=snapshot["id"])
    )
    stale = split_view(conn, nid, method=editor["id"])
    assert stale["stale"] and not stale["form"]["own"]
    assert stale["summary_warning"] == ""
    assert all(not e["summary_warning"] for e in stale["editor_data"])


@pytest.mark.database
def test_primary_edit_uses_real_page_checkboxes_and_can_save(web):
    client, conn, _, _, _ = web
    nid = "04d953778ec882e728f63a6b"
    sid = current_rows(conn, nid)[0]["snapshot_id"]
    conn.execute(
        m.notice_registry.insert().values(
            notice_id=nid,
            snapshot_id=sid,
            checked_at=FIXED_NOW,
            attempts=1,
            result={"outcome": "split", "activities": [], "matches": []},
        )
    )
    page = BeautifulSoup(client.get(f"/discover/{nid}/split").text, "html.parser")
    editors = json.loads(page.select_one("#split-data").string)
    assert len(editors) == 14
    available = {c["value"] for c in page.select('input[name="own"]')}
    for editor in editors:
        assert set(editor["own"] + editor["shared"]) <= available
        assert not set(editor["own"]) & set(editor["shared"])
        for bid in editor["own"] + editor["shared"]:
            assert editor["title"] in page.select_one(f"#{bid} .block-use").get_text()
    editor = next(e for e in editors if e["title"] == "設計師升級任務")
    page = BeautifulSoup(
        client.get(f"/discover/{nid}/split?method={editor['id']}").text, "html.parser"
    )
    own = [c["value"] for c in page.select('input[name="own"][checked]')]
    shared = [c["value"] for c in page.select('input[name="shared"][checked]')]
    assert set(own) == set(editor["own"])
    assert set(shared) == set(editor["shared"]) and own
    fields = {
        c["name"]: c.get("value", "") for c in page.select("#split-editor input[name]")
    }
    fields.update(parent=editor["parent"], own=own, shared=shared)
    response = client.post(
        f"/discover/{nid}/split", data=fields, follow_redirects=False
    )
    assert response.status_code == 303, response.text
    saved = history(conn, nid)[-1]["entries"][-1]["methods"][0]
    assert saved["id"] == editor["id"] and saved["sourceIds"] == own


@pytest.mark.database
def test_primary_unmapped_warning_is_visible_without_javascript(web):
    client, conn, _, _, _ = web
    nid = "04d953778ec882e728f63a6b"
    sid = current_rows(conn, nid)[0]["snapshot_id"]
    snapshot = dict(
        conn.execute(
            sa.select(m.source_snapshots).where(m.source_snapshots.c.id == sid)
        )
        .mappings()
        .one()
    )
    snapshot.update(
        id=sid + "-unmapped",
        filename="unmapped-test.html",
        html=(
            '<div class="content"><h1>公告</h1><div><h3>活動時間：</h3>'
            "<p>共用期間</p></div><div><h3>公告</h3>"
            '<p style="font-size:20pt;font-weight:700">【活動】</p>'
            "<p>活動日期：2026/11/01</p><p>活動資格：101級</p>"
            '<p style="font-size:15pt;font-weight:700">【方法】</p>'
            "<p>可對應的段落</p><li>&lt;script&gt;無法對應&lt;/script&gt;</li></div>"
            "<div><h3>注意事項</h3><p>注意事項內容</p></div></div>"
        ).encode(),
    )
    conn.execute(m.source_snapshots.insert().values(**snapshot))
    conn.execute(
        m.notice_registry.insert().values(
            notice_id=nid,
            snapshot_id=snapshot["id"],
            checked_at=FIXED_NOW,
            attempts=1,
            result={"outcome": "split", "activities": [], "matches": []},
        )
    )
    editor = split_view(conn, nid)["editor_data"][0]
    response = client.get(f"/discover/{nid}/split?method={editor['id']}")
    page = BeautifulSoup(response.text, "html.parser")
    warning = page.select_one("#unmapped-warning")
    assert not warning.has_attr("hidden")
    assert "這個方法的部分原文區塊無法對應，請重新核對勾選" in warning.get_text()
    assert warning.select_one("li").get_text() == "<script>無法對應</script>"
    assert warning.select_one("script") is None
    assert json.loads(page.select_one("#split-data").string)[0]["unmapped"] == [
        "<script>無法對應</script>"
    ]


def state(connection, nid):
    current = current_rows(connection, nid)
    facts = (
        connection.execute(
            sa.select(m.facts).where(
                m.facts.c.activity_version_id.in_([a["version_id"] for a in current])
            )
        )
        .mappings()
        .all()
    )
    return {
        a["id"]: {
            "version": a["version_id"],
            "watch": a["watch_context"],
            "facts": {
                mid: sorted(
                    (
                        f["run_id"],
                        f["snapshot_id"],
                        f["source_id"],
                        f["kind"],
                        f["text"],
                    )
                    for f in facts
                    if f["activity_id"] == a["id"] and f["method_id"] == mid
                )
                for mid in a["payload"]["method_ids"]
            },
        }
        for a in current
    }


@pytest.mark.database
def test_agent_notice_has_no_automatic_tree_or_rule_writes(web):
    client, conn, _, _, _ = web
    nid = "7a4846e574c96cbb1b1b479d"
    view = split_view(conn, nid)
    assert view["agents"] and not view["items"] and not view["rule_methods"]
    before = state(conn, nid)
    assert (
        save(client, nid, own=[view["document"]["blocks"][0]["id"]]).status_code == 303
    )
    after = state(conn, nid)
    assert {aid: after[aid] for aid in before} == before
    added = set(after) - set(before)
    assert len(added) == 1 and next(iter(added)).startswith("manual-")
    assert not any(aid.startswith("beanfun-event-") for aid in after)


@pytest.mark.database
@pytest.mark.parametrize("profile", ["primary", "manual"])
@pytest.mark.parametrize("change_summarized", [False, True])
def test_only_affected_activity_changes_and_unchanged_method_facts_survive_replays(
    web, profile, change_summarized
):
    client, conn, backup, _, _ = web
    if profile == "primary":
        nid = "04d953778ec882e728f63a6b"
        # Register the same source used by Node's current activities, as after
        # an official import. The backup also contains an unrelated older copy.
        sid = current_rows(conn, nid)[0]["snapshot_id"]
        result = {"outcome": "split", "activities": [], "matches": []}
        conn.execute(
            m.notice_registry.insert().values(
                notice_id=nid,
                snapshot_id=sid,
                checked_at=FIXED_NOW,
                attempts=1,
                result=result,
            )
        )
        conn.execute(
            m.notice_imports.insert().values(
                notice_id=nid,
                snapshot_id=sid,
                checked_at=FIXED_NOW,
                attempt=1,
                result=result,
            )
        )
    else:
        candidates = (
            conn.execute(
                sa.select(m.activities.c.notice_id)
                .join(
                    m.activity_versions,
                    (m.activities.c.id == m.activity_versions.c.activity_id)
                    & (
                        m.activities.c.result_fingerprint
                        == m.activity_versions.c.result_fingerprint
                    )
                    & (
                        m.activities.c.source_fingerprint
                        == m.activity_versions.c.source_fingerprint
                    )
                    & (m.activities.c.snapshot_id == m.activity_versions.c.snapshot_id),
                )
                .join(
                    m.facts, m.facts.c.activity_version_id == m.activity_versions.c.id
                )
                .where(m.activities.c.id.like("manual-%"))
                .distinct()
            )
            .scalars()
            .all()
        )
        nid = candidates[0]
    view = split_view(conn, nid)
    before = state(conn, nid)
    pairs = [
        (a, child)
        for a in view["items"]
        for child in a["methods"]
        if (
            bool(before.get(a["id"], {}).get("facts", {}).get(child["id"]))
            if change_summarized
            else any(
                facts
                for mid, facts in before.get(a["id"], {}).get("facts", {}).items()
                if mid != child["id"]
            )
        )
    ]
    assert pairs, "Fixture requires an existing summary for this scenario"
    item, method = pairs[0]
    aid, mid = item["id"], method["id"]
    # A separate manual activity makes the unchanged-activity assertion non-vacuous.
    own = [view["document"]["blocks"][0]["id"]]
    assert (
        save(
            client, nid, title="Unrelated review activity", method="Unrelated", own=own
        ).status_code
        == 303
    )
    baseline = deepcopy(history(conn, nid)[-1])
    initial = before
    before = state(conn, nid)
    assert {key: before[key] for key in initial} == initial
    assert (
        save(
            client, nid, target=mid, parent=aid, method="審查改名方法", own=own
        ).status_code
        == 303
    )
    after = state(conn, nid)
    assert after[aid]["version"] != before[aid]["version"]
    assert not after[aid]["facts"][mid]
    for other in before.keys() - {aid}:
        assert after[other] == before[other]
    unchanged = {
        key: value for key, value in before[aid]["facts"].items() if key != mid
    }
    if not change_summarized:
        assert any(unchanged.values())
    else:
        assert before[aid]["facts"][mid]
    assert {key: after[aid]["facts"][key] for key in unchanged} == unchanged
    assert client.get("/activities/" + aid).status_code == 200
    saved_history = deepcopy(history(conn, nid))

    def reward_rows():
        vids = [row["version_id"] for row in current_rows(conn, nid)]
        return sorted(
            (r.id, r.activity_version_id, r.method_id, r.name)
            for r in conn.execute(
                sa.select(
                    m.rewards.c.id,
                    m.rewards.c.activity_version_id,
                    m.rewards.c.method_id,
                    m.rewards.c.name,
                ).where(m.rewards.c.activity_version_id.in_(vids))
            )
        )

    saved_rewards = reward_rows()
    # Idempotent reapply, full import, then the existing-backup fast path.
    reapply_splits(conn, FIXED_NOW, nid)
    assert state(conn, nid) == after
    assert reward_rows() == saved_rewards

    # The same Node backup must remain stable after both normal and fast imports.
    def rewards_hash():
        rows = [
            dict(r)
            for r in conn.execute(
                sa.select(m.rewards).order_by(m.rewards.c.id)
            ).mappings()
        ]
        return hashlib.sha256(
            json.dumps(rows, sort_keys=True, default=str).encode()
        ).hexdigest()

    baseline_hash = rewards_hash()
    frozen_hashes = {
        str(p): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in Path("eval").rglob("*")
        if p.is_file()
    }
    import_backup(conn, backup)
    assert rewards_hash() == baseline_hash
    import_backup(conn, backup)
    assert rewards_hash() == baseline_hash
    assert all(
        hashlib.sha256(Path(p).read_bytes()).hexdigest() == digest
        for p, digest in frozen_hashes.items()
    )
    import_backup(conn, changed_backup({"schedule.json": b'{"enabled":false}'}))
    assert state(conn, nid) == after
    assert reward_rows() == saved_rewards
    import_backup(conn, backup)
    assert state(conn, nid) == after and history(conn, nid) == saved_history
    assert reward_rows() == saved_rewards
    assert (
        save(client, nid, parent=aid, method="新增方法無摘要", own=own).status_code
        == 303
    )
    added_mid = history(conn, nid)[-1]["entries"][-1]["methods"][0]["id"]
    added = state(conn, nid)
    assert not added[aid]["facts"][added_mid]
    assert {key: added[aid]["facts"][key] for key in unchanged} == unchanged
    assert save(client, nid, action="remove", target=added_mid).status_code == 303
    assert state(conn, nid) == after
    # Restore compares split versions rather than rebuilding the whole notice.
    assert (
        save(client, nid, action="restore", version=str(baseline["id"])).status_code
        == 303
    )
    restored = state(conn, nid)
    assert {key: restored[aid]["facts"][key] for key in unchanged} == unchanged
    assert all(restored[other] == before[other] for other in before.keys() - {aid})
