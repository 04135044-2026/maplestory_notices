"""Review regressions: agent-only bases and selective summary preservation."""

from copy import deepcopy

import pytest
import sqlalchemy as sa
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
    # Idempotent reapply, full import, then the existing-backup fast path.
    reapply_splits(conn, FIXED_NOW, nid)
    assert state(conn, nid) == after
    import_backup(conn, changed_backup({"schedule.json": b'{"enabled":false}'}))
    assert state(conn, nid) == after
    import_backup(conn, backup)
    assert state(conn, nid) == after and history(conn, nid) == saved_history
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
