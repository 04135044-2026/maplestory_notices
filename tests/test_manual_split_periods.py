"""Manual period regressions using the recorded New Ren announcement."""

from copy import deepcopy
from datetime import date

import pytest
import sqlalchemy as sa
from test_discovery import web as web
from test_manual_splits import save
from test_node_import import frozen_backup as frozen_backup
from test_node_import import imported as imported
from test_node_import import imported_store as imported_store

from app import models as m
from app.calendar import calendar_month
from app.corrections import append_version
from app.manual_splits import combine, split_view
from app.node_backup.catalog import load_catalog
from app.node_backup.html import fingerprint
from app.notice_rules import pin_rules
from app.periods import FIXED_NOW, database_timelines, period_text
from app.row_builder import build_rows
from app.row_writer import write_rows
from app.rule_splitting import split_notice
from app.split_projection import current_rows
from app.split_rules import manual_activity, review_document


@pytest.fixture
def period_web(web, monkeypatch):
    client, conn, backup, _, _ = web
    monkeypatch.setattr(conn, "commit", lambda: None)
    # Real frozen HTML: sentinel global range, yearless local range and two
    # reward methods. K1-K3's announcement is deliberately not used here.
    agent = deepcopy(
        next(
            a
            for a in load_catalog(backup)
            if a["id"] == "agent-12a82dfc136fa3acb5e56013"
        )
    )
    # Import the recorded model tree under a fresh v2 notice, leaving the
    # frozen Node notice and its immutable rule choice intact.
    url = agent["officialUrl"] + "&period-regression=61"
    nid = fingerprint(url)[:24]
    agent.update(id="agent-period-regression-61", officialUrl=url)
    for index, method in enumerate(agent["methods"]):
        method["id"] = agent["id"] + f"-method-{index}"
    filename = agent["discoverySnapshot"]
    rows, _ = build_rows(
        notices={nid: {"id": nid, "url": url, "title": "新職業蓮", "kind": "version"}},
        snapshot_data={
            filename: {
                "notice_id": nid,
                "html": backup.files[filename],
                "captured_at": FIXED_NOW,
            }
        },
        items=[agent],
        comparison_time=FIXED_NOW,
    )
    conn.execute(m.notices.insert(), list(rows["notices"].values()))
    pin_rules(conn, [nid], "v2")
    write_rows(conn, rows)
    sid = current_rows(conn, nid)[0]["snapshot_id"]
    conn.execute(
        m.notice_registry.insert().values(
            notice_id=nid,
            snapshot_id=sid,
            published_date=date(2026, 12, 1),
            checked_at=FIXED_NOW,
            attempts=1,
            result={"outcome": "split", "activities": [], "matches": []},
        )
    )
    notice = {
        "id": nid,
        "url": url,
        "title": "新職業蓮",
        "kind": "version",
        "rule_version": "v2",
        "published_date": date(2026, 12, 1),
    }
    html = backup.files[filename].decode("utf-8")
    document = review_document(html)
    entries = []
    for title, own in (
        ("每週任務", ["B14", "B15", "B16", "B17", "B18"]),
        ("養成任務", ["B20", "B21", "B22", "B23", "B24"]),
    ):
        entries.append(
            manual_activity(
                document,
                {
                    "fingerprint": [document["fingerprint"]],
                    "title": [title],
                    "method": [title],
                    "own": own,
                    "shared": ["B2", "B9", "B10"],
                },
                [],
                notice,
            )
        )
    # Seed the normalized v2 baseline through the existing non-agent path.
    # Reloading this same notice now detects its persisted model activity.
    items = [
        item
        for item in combine(notice, html, entries)
        if item["id"] in {e["id"] for e in entries}
    ]
    for item in items:
        item["discoverySnapshot"] = filename
        # Persist the official period scope carried by the original rule tree.
        # Manual saving must reconstruct this period context after replacing
        # the original source roles with checkbox selections.
        version = next(
            s
            for a in split_notice(notice, html, "v2")
            for s in a["sources"]
            if s["scope"] == "版本共用期間"
        )
        item["sources"] = [
            version if s["id"] == version["id"] else s for s in item["sources"]
        ]
    rows, _ = build_rows(
        notices={nid: notice},
        items=items,
        snapshot_data={
            filename: {
                "notice_id": nid,
                "html": backup.files[filename],
                "captured_at": FIXED_NOW,
            }
        },
        comparison_time=FIXED_NOW,
        summaries={
            e["methods"][0]["id"]: {
                "provider": "gemini",
                "model": "gemini-test",
                "at": FIXED_NOW.isoformat(),
                "facts": {
                    "steps": [
                        {
                            "source": e["methods"][0]["sourceIds"][0],
                            "text": "依公告條件完成任務。",
                        }
                    ]
                },
            }
            for e in entries
        },
    )
    write_rows(conn, rows)
    conn.execute(
        m.imported_split_reviews.insert().values(
            notice_id=nid,
            snapshot_id=sid,
            entries=entries,
        )
    )
    assert split_view(conn, nid)["agents"]
    return client, conn, nid, entries


def period_state(conn, nid):
    aids = {a["id"] for a in current_rows(conn, nid)}
    return {
        key: {
            kind: (period_text(value), value)
            for kind, value in periods.items()
            if kind in {"participation", "claim", "opening", "effect"}
        }
        for key, periods in database_timelines(conn).items()
        if key[0] in aids
    }


@pytest.mark.database
def test_unchanged_manual_save_preserves_participation_and_calendar(period_web):
    client, conn, nid, entries = period_web
    entry = entries[0]
    aid, method = entry["id"], entry["methods"][0]
    before = period_state(conn, nid)
    assert before[(aid, None)]["participation"][0] == (
        "2026/12/03 ～ 2027/02/24（時刻未載明）"
    )
    calendar = calendar_month(conn, "2026-12", now=FIXED_NOW, notice=nid)
    assert (
        save(
            client,
            nid,
            target=method["id"],
            parent=aid,
            method=method["title"],
            own=method["sourceIds"],
            shared=method["sharedSourceIds"],
        ).status_code
        == 303
    )
    assert period_state(conn, nid) == before
    assert calendar_month(conn, "2026-12", now=FIXED_NOW, notice=nid) == calendar


def saved_rows(conn, tables, aids):
    return {
        table.name: list(
            conn.execute(
                sa.select(table)
                .where(
                    sa.true() if table is m.watches else table.c.activity_id.in_(aids)
                )
                .order_by(*table.primary_key.columns)
            ).mappings()
        )
        for table in tables
    }


@pytest.mark.database
def test_manual_save_keeps_other_activity_facts_rewards_and_personal_records(
    period_web,
):
    client, conn, nid, entries = period_web
    edited, other = entries
    aid, method = other["id"], other["methods"][0]
    append_version(
        conn, aid, method["id"], "steps", "save", "保留修正", {}, method["title"]
    )
    assert (
        client.post("/watch", data={"id": aid}, follow_redirects=False).status_code
        == 303
    )
    assert (
        client.post(
            f"/activities/{aid}/infographic",
            data={
                "action": "save",
                "big_number": "61",
                "number_label": "任務",
                "advice": "保留筆記",
            },
            follow_redirects=False,
        ).status_code
        == 303
    )
    tables = (
        m.facts,
        m.rewards,
        m.correction_versions,
        m.watches,
        m.infographic_versions,
    )
    aids = [a["id"] for a in current_rows(conn, nid) if a["id"] != edited["id"]]
    before = saved_rows(conn, tables, aids)
    assert all(before.values()), "Each preservation assertion needs real stored records"
    model_before = [a for a in current_rows(conn, nid) if a["id"].startswith("agent-")]
    versions_before = {
        a["id"]: a["version_id"] for a in current_rows(conn, nid) if a["id"] in aids
    }
    method = edited["methods"][0]
    assert (
        save(
            client,
            nid,
            target=method["id"],
            parent=edited["id"],
            method=method["title"],
            own=method["sourceIds"],
            shared=method["sharedSourceIds"],
        ).status_code
        == 303
    )
    assert saved_rows(conn, tables, aids) == before
    assert {
        a["id"]: a["version_id"] for a in current_rows(conn, nid) if a["id"] in aids
    } == versions_before
    assert [
        a for a in current_rows(conn, nid) if a["id"].startswith("agent-")
    ] == model_before


@pytest.mark.database
def test_moved_manual_method_keeps_normalized_participation(period_web):
    client, conn, nid, entries = period_web
    source, target = entries
    method = source["methods"][0]
    before = period_state(conn, nid)[(source["id"], method["id"])]
    assert before["participation"][0] == "2026/12/03 ～ 2027/02/24（時刻未載明）"
    assert (
        save(
            client,
            nid,
            target=method["id"],
            parent=target["id"],
            method=method["title"],
            own=method["sourceIds"],
            shared=method["sharedSourceIds"],
        ).status_code
        == 303
    )
    assert (
        conn.scalar(
            sa.select(m.methods.c.activity_id).where(m.methods.c.id == method["id"])
        )
        == target["id"]
    )
    assert period_state(conn, nid)[(target["id"], method["id"])] == before
