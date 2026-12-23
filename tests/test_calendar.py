"""Calendar boundaries and dated originals use synthetic, non-held-out data."""

from copy import deepcopy
from datetime import UTC, datetime

import pytest

from app.calendar import build_month, calendar_month

NOW = datetime(2030, 5, 31, 18, tzinfo=UTC)


def period(start="2030-06-02", end="2030-06-28", source="p"):
    return {
        "start": {"date": start},
        "end": {"date": end},
        "source": {"id": source, "text": "官方期間"},
    }


def record():
    return {
        "activity_id": "a",
        "activity_title": "測試活動",
        "notice_id": "n",
        "notice_title": "測試公告",
        "timeline": {"participation": period()},
        "methods": [],
    }


def events(result):
    return [e for values in result["days"].values() for e in values]


@pytest.mark.parametrize("month", ["2030-06", "2030-07"])
@pytest.mark.parametrize(
    ("clock", "claim", "expected"),
    [
        ("2030-07-10T11:59:00+08:00", False, "進行中"),
        ("2030-07-10T12:01:00+08:00", False, "已結束"),
        ("2030-07-10T12:01:00+08:00", True, "仍可領獎"),
    ],
)
def test_unknown_exclusion_preserves_other_projections(
    monkeypatch, month, clock, claim, expected
):
    from app import calendar
    from app.periods import activity_state

    r = record()
    r["watched"] = True
    r["timeline"] = {"participation": period("2030-06-02", "2030-07-10")}
    r["timeline"]["participation"]["end"]["exact"] = (
        datetime.fromisoformat("2030-07-10T12:00:00+08:00").timestamp() * 1000
    )
    if claim:
        r["timeline"]["claim"] = period("2030-07-09", "2030-07-20")
    r["methods"] = [
        {
            "method_id": "m",
            "title": "未知方法",
            "timeline": {
                "participation": {"source": {"id": "u", "text": "時間待公布"}}
            },
            "own_sources": [{"source_id": "reset", "text": "每週重置，時間待公布"}],
        }
    ]
    now = datetime.fromisoformat(clock)
    assert activity_state(r["timeline"], now) == expected
    monkeypatch.setattr(
        calendar,
        "method_reset_rules",
        lambda *_: {"rules": [], "pending": [{"reason": "synthetic pending rule"}]},
    )
    for filters in ({}, {"watched": True}, {"notice": "n"}):
        actual = build_month([r], month, now=now, **filters)
        assert actual["reset_pending"]
        # Disabling only the new state gate reproduces the previous projection.
        with monkeypatch.context() as patch:
            patch.setattr(calendar, "activity_state", lambda *_: "時間待確認")
            previous = build_month([r], month, now=now, **filters)
        assert previous["unknown"]
        assert actual["unknown"] == (
            [] if expected == "已結束" else previous["unknown"]
        )
        assert {k: v for k, v in actual.items() if k != "unknown"} == {
            k: v for k, v in previous.items() if k != "unknown"
        }


def test_unknown_activity_without_dates_keeps_content_and_order(monkeypatch):
    from app import calendar

    r = record()
    r["timeline"] = {"participation": {"source": {"id": "u", "text": "待公布"}}}
    r["announcement_period"] = period()
    r["methods"] = [
        {
            "method_id": "m",
            "title": "方法",
            "timeline": {"claim": {"source": {"id": "c", "text": "領獎待公布"}}},
        }
    ]
    actual = build_month([r], "2030-06", now=NOW)
    with monkeypatch.context() as patch:
        patch.setattr(calendar, "activity_state", lambda *_: "時間待確認")
        previous = build_month([r], "2030-06", now=NOW)
    assert actual == previous
    assert [(e["kind"], e["method_id"]) for e in actual["unknown"]] == [
        ("start", None),
        ("end", None),
        ("claim_end", "m"),
    ]


def test_calendar_announcement_state_matches_activity_page(summary_db, monkeypatch):
    from sqlalchemy import select
    from test_summary_apply import HTML, reimport

    from app import calendar
    from app import models as m
    from app.notes import activity_note

    connection, *_ = summary_db
    # Only the notice has dates; activity boundaries remain unknown.
    html = (
        HTML.replace("2030", "2030")
        .replace("活動日期：2026/01/01 ~ 2026/12/31", "活動日期：待公布")
        .replace("2026/01/01 ~ 2026/12/31", "2030/06/01 ~ 2030/06/30")
    )
    reimport(connection, html)
    aid = connection.scalar(
        select(m.activities.c.id).where(m.activities.c.title == "Alpha")
    )
    now = datetime.fromisoformat("2030-08-02T12:00:00+08:00")
    note = activity_note(connection, aid, now=now)
    assert note["state"] == "已結束"
    assert (
        activity_note(connection, aid, now=now, supplement_notice=False)["state"]
        == "時間待確認"
    )
    actual = calendar_month(connection, "2030-06", now=now)
    with monkeypatch.context() as patch:
        patch.setattr(calendar, "activity_state", lambda *_: "時間待確認")
        previous = calendar_month(connection, "2030-06", now=now)
    assert any(e["activity_id"] == aid for e in previous["unknown"])
    assert not any(e["activity_id"] == aid for e in actual["unknown"])


def test_distinct_methods_share_one_boundary_and_merge_daily_originals():
    r = record()
    r["activity_title"] = "星期天楓之谷 測試"
    r["methods"] = [
        {
            "method_id": mid,
            "title": title,
            "timeline": {
                "participation": period(),
                "claim": period(end="2030-06-30", source=mid),
            },
            "own_sources": [
                {"source_id": mid + str(i), "text": text}
                for i, text in enumerate(["6/9", title, "6/16", title + "二"])
            ],
        }
        for mid, title in [("first", "優惠甲"), ("second", "優惠乙")]
    ]
    result = build_month([r], "2030-06", now=NOW)
    claim = result["days"]["2030-06-30"]
    assert len(claim) == 1
    assert claim[0]["title"] == r["activity_title"]
    assert claim[0]["method_id"] is None
    assert claim[0]["url"] == "/activities/a"
    assert claim[0]["source_id"] == "first"
    assert claim[0]["source_text"] == "官方期間"
    daily = result["days"]["2030-06-09"]
    assert len(daily) == 1
    assert [s["text"] for s in daily[0]["sources"]] == ["優惠甲", "優惠乙"]


@pytest.mark.parametrize(
    ("start", "end", "claim", "months"),
    [
        ("2020-01-01", "2020-01-31", None, []),
        ("2030-05-01", "2030-07-31", None, ["05", "06", "07"]),
        ("2030-05-01", "2030-05-31", "2030-06-20", []),
        (None, None, None, []),
    ],
)
def test_unknown_boundaries_only_overlap_known_related_span(start, end, claim, months):
    r = record()
    r["timeline"] = {"participation": {"source": {"id": "u", "text": "待公布"}}}
    if start:
        r["announcement_period"] = period(start, end)
    if claim:
        r["methods"] = [
            {
                "method_id": "m",
                "title": "領獎",
                "timeline": {"claim": period(end=claim)},
            }
        ]
        r["methods"][0]["timeline"]["claim"].pop("start")
    for month in ["04", "05", "06", "07", "08"]:
        unknown = build_month([r], "2030-" + month, now=NOW)["unknown"]
        assert bool(unknown) == (month in months)


def test_phase_boundaries_fall_back_to_parent_source_id_keep_phase_text():
    r = record()
    r["timeline"] = {
        "participation": {
            "source": {"id": "whole", "text": "整段期間"},
            "phases": [{**period(), "source": {"text": "第一波期間"}}],
        }
    }
    result = events(build_month([r], "2030-06", now=NOW))
    assert [(e["source_id"], e["source_text"]) for e in result] == [
        ("whole", "第一波期間"),
        ("whole", "第一波期間"),
    ]


def test_activity_and_repeated_method_boundaries_deduplicate_with_distinct_methods():
    r = record()
    r["methods"] = [
        {"method_id": mid, "title": title, "timeline": timeline}
        for mid, title, timeline in [
            ("same", "測試活動", r["timeline"]),
            ("one", "兌換", {"claim": period(end="2030-06-30")}),
            ("duplicate", "兌換", {"claim": period(end="2030-06-30")}),
            ("other", "測試活動", {"claim": period(end="2030-06-29")}),
        ]
    ]
    result = events(build_month([r], "2030-06", now=NOW))
    assert [(e["kind"], e["date"], e["title"]) for e in result] == [
        ("start", "2030-06-02", "測試活動"),
        ("end", "2030-06-28", "測試活動"),
        ("claim_end", "2030-06-29", "測試活動"),
        ("claim_end", "2030-06-30", "測試活動"),
    ]
    assert result[-1]["url"] == "/activities/a"
    assert result[-1]["source_id"] == "p"


def test_dated_benefits_use_shared_parser_keep_only_that_day_and_source_order(
    monkeypatch,
):
    from app import calendar

    r = record()
    r["activity_title"] = "星期天楓之谷 測試"
    sources = [
        {"source_id": str(i), "text": text}
        for i, text in enumerate(
            [
                "12/8",
                "優惠甲",
                "優惠乙",
                "1/5",
                "優惠丙",
                "優惠丁",
            ]
        )
    ]
    r["timeline"] = {"participation": period("2030-12-01", "2031-01-31")}
    r["methods"] = [
        {
            "method_id": "m",
            "title": "每週優惠",
            "timeline": r["timeline"],
            "own_sources": sources,
        }
    ]
    before = deepcopy(r)
    calls = []
    parser = calendar.date_groups

    def tracked(*args):
        calls.append(args)
        return parser(*args)

    monkeypatch.setattr(calendar, "date_groups", tracked)
    result = build_month([r], "2031-01", now=NOW)
    daily = [e for e in events(result) if e["kind"] == "sunday"]
    assert len(calls) == 1
    assert [(e["date"], e["source_id"]) for e in daily] == [("2031-01-05", "3")]
    assert [s["text"] for s in daily[0]["sources"]] == ["優惠丙", "優惠丁"]
    assert r == before
    sources[3]["text"] = "2/5"
    assert not [
        e for e in events(build_month([r], "2030-12", now=NOW)) if e["kind"] == "sunday"
    ]
    assert {e["kind"] for e in events(build_month([r], "2030-12", now=NOW))} == {
        "start"
    }


def test_unknown_boundaries_keep_original_without_guessing_and_ignore_effect_makeup():
    r = record()
    r["announcement_period"] = period()
    r["timeline"] = {
        "participation": {"source": {"id": "unclear", "text": "日期另行公布"}},
        "effect": period(),
        "makeup": period(),
        "opening": period(),
    }
    result = build_month([r], "2030-06", now=NOW)
    assert events(result) == []
    assert [
        (e["kind"], e["source_id"], e["source_text"]) for e in result["unknown"]
    ] == [
        ("start", "unclear", "日期另行公布"),
        ("end", "unclear", "日期另行公布"),
    ]
    r["timeline"]["participation"]["permanent"] = True
    assert not build_month([r], "2030-06", now=NOW)["unknown"]


def test_notice_bars_aggregate_activities_and_respect_explicit_announcement():
    a, b = record(), record()
    b.update(
        activity_id="b", timeline={"participation": period("2030-05-20", "2030-07-12")}
    )
    result = build_month([a, b], "2030-06", now=NOW)
    assert len(result["bars"]) == 1
    assert result["bars"][0] == {
        "notice_id": "n",
        "title": "測試公告",
        "start": "2030-05-20",
        "end": "2030-07-12",
        "inferred": True,
        "description": "依活動日期彙整",
    }
    for r in (a, b):
        r["announcement_period"] = period("2030-06-01", "2030-06-30")
    assert build_month([a, b], "2030-06", now=NOW)["bars"][0]["inferred"] is False
    assert not build_month([a, b], "2032-06", now=NOW)["bars"]


def test_phases_exact_dates_taipei_fallback_empty_month_and_filters():
    a, b = record(), record()
    b.update(activity_id="b", notice_id="other", watched=True)
    a["timeline"] = {
        "participation": {"phases": [period(), period("2030-07-01", "2030-07-05")]}
    }
    a["timeline"]["claim"] = {"end": {"exact": NOW.timestamp() * 1000}}
    result = build_month([a, b], "broken", now=NOW, notice="n")
    assert result["month"] == "2030-06" and result["today"] == "2030-06-01"
    assert len(result["days"]) == 30
    assert result["days"]["2030-06-01"][0]["kind"] == "claim_end"
    assert set(result["notices"]) == {"n", "other"}
    assert {
        e["activity_id"]
        for e in events(build_month([a, b], "2030-06", now=NOW, watched=True))
    } == {"b"}
    empty = build_month([a], "2030-06", now=NOW, watched=True)
    assert empty["empty_watches"] and not events(empty) and not empty["bars"]
    assert not events(build_month([a], "2032-06", now=NOW))
    for invalid in (None, "2030-13", "2030-6", "0000-01"):
        assert build_month([], invalid, now=NOW)["month"] == "2030-06"
    with pytest.raises(ValueError, match="timezone"):
        build_month([], "2030-06", now=NOW.replace(tzinfo=None))


def test_database_loader_reads_only_current_versions(summary_db):
    from sqlalchemy import event, select
    from test_summary_apply import HTML, reimport

    from app import models as m

    connection, *_ = summary_db
    old = set(connection.scalars(select(m.activity_versions.c.id)))
    reimport(
        connection, HTML.replace("2026/01/01 ~ 2026/12/31", "2030/06/02 ~ 2030/06/28")
    )
    assert old < set(connection.scalars(select(m.activity_versions.c.id)))
    statements = []

    def capture(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(connection, "before_cursor_execute", capture)
    try:
        result = calendar_month(connection, "2030-06", now=NOW)
        history = calendar_month(connection, "2026-10", now=NOW)
    finally:
        event.remove(connection, "before_cursor_execute", capture)
    assert events(result)
    assert not events(history)
    assert statements and all(
        s.lstrip().upper().startswith("SELECT") for s in statements
    )


def test_database_dated_evidence_matches_activity_page_and_reward_watch(summary_db):
    from sqlalchemy import select
    from test_summary_apply import HTML, reimport

    from app import models as m
    from app.date_groups import date_groups
    from app.notes import activity_note
    from app.watch import current_targets, watch_key

    connection, *_ = summary_db
    html = (
        HTML.replace("Alpha", "星期天楓之谷 測試")
        .replace("2026/01/01 ~ 2026/12/31", "2030/06/01 ~ 2030/07/31")
        .replace(
            "<p>完成任務可領取測試幣十枚</p>",
            "<p>6/9</p><p>測試優惠甲</p><p>6/16</p><p>測試優惠乙</p>",
        )
    )
    reimport(connection, html)
    aid = connection.scalar(
        select(m.activities.c.id).where(m.activities.c.title == "星期天楓之谷 測試")
    )
    assert aid
    note = activity_note(connection, aid, now=NOW)
    expected = [
        g
        for method in note["methods"]
        if (grouped := date_groups(method["own_sources"], method["participation"]))
        for g in grouped["groups"]
    ]
    actual = [
        e
        for e in events(calendar_month(connection, "2030-06", now=NOW))
        if e["kind"] == "sunday"
    ]
    assert expected
    assert [(e["date"], e["sources"]) for e in actual] == [
        (g["date"], g["sources"]) for g in expected
    ]
    # The discovery-only fixture has no extracted rewards. Attach a synthetic
    # current reward watch identity in the same shape as an imported version.
    method = note["methods"][0]["id"]
    target = {
        "id": watch_key(aid, method, "測試獎勵"),
        "kind": "reward",
        "label": "測試獎勵",
        "version": "test-version",
        "url": f"/activities/{aid}#{method}",
    }
    version = (
        connection.execute(
            select(m.activity_versions)
            .join(
                m.activities,
                (m.activity_versions.c.activity_id == m.activities.c.id)
                & (m.activity_versions.c.snapshot_id == m.activities.c.snapshot_id)
                & (
                    m.activity_versions.c.source_fingerprint
                    == m.activities.c.source_fingerprint
                )
                & (
                    m.activity_versions.c.result_fingerprint
                    == m.activities.c.result_fingerprint
                ),
            )
            .where(m.activities.c.id == aid)
        )
        .mappings()
        .one()
    )
    connection.execute(
        m.activity_versions.update()
        .where(m.activity_versions.c.id == version["id"])
        .values(watch_context=[*(version["watch_context"] or []), target])
    )
    assert target["id"] in current_targets(connection)
    connection.execute(
        m.watches.insert().values(
            id=target["id"],
            kind=target["kind"],
            label=target["label"],
            version=target["version"],
            seen_version=target["version"],
        )
    )
    watched = calendar_month(connection, "2030-06", now=NOW, watched=True)
    assert not watched["empty_watches"]
    assert {e["activity_id"] for e in events(watched)} == {
        target["url"].split("/activities/")[1].split("#")[0]
    }


from test_summary_apply import summary_db as summary_db  # noqa: E402
