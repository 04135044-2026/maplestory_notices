"""Tracking parity with the offline Node oracle; no Node execution in pytest."""

import json
from datetime import datetime

import pytest
from test_node_import import frozen_backup as frozen_backup
from test_node_import import imported as imported
from test_node_import import imported_store as imported_store

from app.config import ROOT
from app.node_backup.catalog import load_catalog
from app.periods import FIXED_NOW
from app.source_tracking import (
    activity_tracking,
    database_tracking,
    source_tracking,
    tracking_state,
)


def activity(name, participation, claim=None):
    return {
        "id": name,
        "title": name,
        "officialUrl": "https://maplestory.beanfun.com/bulletin?bid=1",
        "sources": [],
        "methods": [],
        "local": [
            {"id": str(i), "text": value}
            for i, value in enumerate([participation, *([claim] if claim else [])])
        ],
    }


def test_node_tracking_assertions_and_source_union():
    now = datetime.fromisoformat("2026-11-12T14:10:00+08:00")
    expired = activity("expired", "活動時間：2026/10/01 09:00 ~ 2026/10/13 14:10")
    grace = activity("grace", "活動時間：2026/10/01 09:00 ~ 2026/10/13 14:11")
    claim = activity("claim", expired["local"][0]["text"], "領獎期限：至 2026/11/20")
    unknown = activity("unknown", expired["local"][0]["text"], "領獎期限：另行公告")
    assert activity_tracking(expired, now)["track"] is False
    assert activity_tracking(grace, now)["reason"] == "最後期限結束未滿 30 天"
    assert activity_tracking(claim, now)["reason"] == "領獎期限尚未結束"
    assert activity_tracking(unknown, now)["reason"] == "期限待確認"
    sources = source_tracking([expired, claim], {}, now)
    assert sum(a["track"] for a in sources[claim["officialUrl"]]) == 1
    claim["linkedSources"] = [{"url": "linked"}]
    claim["relatedNotices"] = [{"id": "related"}]
    sources = source_tracking([claim], {"related": {"url": "supplement"}}, now)
    assert set(sources) == {claim["officialUrl"], "linked", "supplement"}


@pytest.mark.parametrize(
    ("period", "reason"),
    [
        ({"participation": {"permanent": True}}, "常駐活動"),
        ({"participation": {}}, "期限待確認"),
        ({"participation": {"end": {"date": "2026-11-12"}}}, "參加期限尚未結束"),
        (
            {
                "participation": {"end": {"date": "2026-09-01"}},
                "effect": {"end": {"date": "2026-11-20"}},
            },
            "效果或補完期限尚未結束",
        ),
        (
            {
                "participation": {"end": {"date": "2026-09-01"}},
                "makeup": [{"end": {"date": "2026-11-20"}}],
            },
            "效果或補完期限尚未結束",
        ),
    ],
)
def test_tracking_reasons_and_end_of_taipei_day(period, reason):
    assert (
        tracking_state([period], datetime.fromisoformat("2026-11-12T23:59:59+08:00"))[
            "reason"
        ]
        == reason
    )


def test_makeup_is_parsed_and_method_deadline_keeps_source_alive():
    item = activity("makeup", "活動時間：2026/09/01 ~ 2026/09/02")
    item["local"].append({"id": "m", "text": "補完期限：2026/11/20 截止"})
    assert (
        activity_tracking(item, datetime.fromisoformat("2026-11-12T00:00:00+08:00"))[
            "reason"
        ]
        == "效果或補完期限尚未結束"
    )
    with pytest.raises(ValueError, match="timezone"):
        activity_tracking(item, datetime(2026, 11, 12))


def test_every_frozen_activity_matches_node_tracking(frozen_backup):
    expected = json.loads(
        (ROOT / "tests/fixtures/node_tracking.json").read_text(encoding="utf-8")
    )
    actual = [
        {"id": item["id"], **activity_tracking(item, FIXED_NOW)}
        for item in load_catalog(frozen_backup)
    ]
    assert actual == expected


@pytest.mark.database
def test_database_tracking_matches_node_at_fixed_clock(imported):
    connection, _, _ = imported
    expected = json.loads(
        (ROOT / "tests/fixtures/node_tracking.json").read_text(encoding="utf-8")
    )
    states, sources = database_tracking(connection, FIXED_NOW)
    expected = [
        {**e, "reason": "期限待確認"}
        if e["id"]
        in {"agent-c206bf909997ea0c51d26569", "agent-203ebf2181e519b97a55b6d2"}
        else e
        for e in expected
    ]
    assert [{"id": e["id"], **states[e["id"]]} for e in expected] == expected
    assert len(states) == 75 and sum(s["track"] for s in states.values()) == 66
    assert sources
