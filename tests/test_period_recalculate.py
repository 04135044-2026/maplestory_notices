"""Reference years, phase gaps and atomic offline period recalculation."""

from datetime import UTC, date, datetime

import pytest
import sqlalchemy as sa
from test_summary_apply import reimport
from test_summary_apply import summary_db as summary_db

from app import models as m
from app.notice_periods import announcement_period
from app.period_recalculate import apply_activity, plan_activity
from app.period_reference import inferred_range, reference_date
from app.periods import (
    TAIPEI,
    activity_state,
    period_text,
    reward_availability,
    timeline,
)
from app.summary_content import prepare_input
from app.summary_sources import load_contexts


@pytest.mark.parametrize(
    "text,start,end",
    [
        ("12/2 ~ 4/6", "2026-12-02", "2027-04-06"),
        ("12/31 ~ 1/26", "2026-12-31", "2027-01-26"),
        ("6/1 ~ 7/1", None, None),
    ],
)
def test_unique_year_window(text, start, end):
    value = inferred_range({"id": "B1", "text": text}, date(2026, 12, 1))
    assert value.get("start", {}).get("date") == start
    assert value.get("end", {}).get("date") == end
    assert not inferred_range({"text": text}, None).get("start")


def test_official_reference_priority_and_taipei_image_date():
    stamp = int(datetime(2025, 11, 30, 18, tzinfo=UTC).timestamp() * 1000)
    html = f'<img src="https://tw.hicdn.beanfun.com/WebImage/{stamp}.png">'
    assert reference_date(html) == date(2025, 12, 1)
    assert reference_date(html, date(2026, 12, 1)) == date(2026, 12, 1)
    assert reference_date(html.replace("tw.hicdn.beanfun.com", "evil.test")) is None
    assert reference_date("") is None
    whole = announcement_period(
        '<div class="content"><div><h3>活動時間：</h3>'
        "<p>1900/01/01 ~ 2100/12/31</p></div>"
        "<p>活動日期：12/3 ~ 2/24</p>" + html + "</div>"
    )
    assert whole["start"]["date"] == "2025-12-03"
    assert whole["end"]["date"] == "2026-02-24"


@pytest.mark.parametrize("second,connected", [("1/13", True), ("1/20", False)])
def test_modern_phase_prefixes_and_gaps(second, connected):
    sources = [
        {"id": "B1", "text": "活動日期："},
        {"id": "B2", "text": " └ 第一波：12/2 ~ 1/12"},
        {"id": "B3", "text": f"└ 第二波：{second} ~ 2/23"},
    ]
    item = {
        "id": "a",
        "sources": [
            {"id": "V", "text": "1900/01/01 ~ 2100/12/31", "scope": "版本共用期間"},
            *sources,
        ],
        "local": sources,
        "period_rule": "v2",
        "period_reference": date(2026, 12, 1),
    }
    periods = timeline(item)
    assert bool(periods["participation"].get("start")) == connected
    for day in [
        (2026, 12, 2),
        (2027, 1, 12),
        (2027, 1, 13 if connected else 20),
        (2027, 2, 23),
    ]:
        for hour, minute in [(0, 0), (23, 59)]:
            now = datetime(*day, hour, minute, tzinfo=TAIPEI)
            assert activity_state(periods, now) == "進行中"
            assert reward_availability(periods, now) == "participation"
    if not connected:
        for now in (
            datetime(2027, 1, 13, tzinfo=TAIPEI),
            datetime(2027, 1, 19, 23, 59, tzinfo=TAIPEI),
        ):
            assert activity_state(periods, now) == "尚未開始"
            assert reward_availability(periods, now) is None
    assert activity_state(periods, datetime(2027, 1, 15, 4, tzinfo=UTC)) == (
        "進行中" if connected else "尚未開始"
    )
    assert activity_state(periods, datetime(2027, 1, 22, 4, tzinfo=UTC)) == "進行中"
    assert "第一波 2026/12/02 ～ 2027/01/12" in period_text(periods["participation"])
    item.update(local=[], date=sources[0])
    assert timeline(item)["participation"] == periods["participation"]
    assert (
        timeline(item, {"sourceIds": []})["participation"] == periods["participation"]
    )
    item.pop("period_rule")
    assert not timeline(item)["participation"].get("phases")


@pytest.mark.database
def test_recalculation_atomic_idempotent_and_summary_inputs_unchanged(
    summary_db, monkeypatch
):
    conn, nid, *_ = summary_db
    html = (
        '<div class="content"><h1>Summary</h1><div><h3>活動時間：</h3>'
        "<p>1900/01/01 ~ 2100/12/31</p></div><div><h3>Summary</h3>"
        "<h2>Alpha</h2><p>活動日期：12/2 ~ 4/6</p><p>獎勵</p></div>"
        '<img src="https://tw.hicdn.beanfun.com/WebImage/1796054400000.png"></div>'
    )
    reimport(conn, html)
    aid = conn.scalar(
        sa.select(m.activities.c.id).where(
            m.activities.c.notice_id == nid, m.activities.c.title == "Alpha"
        )
    )
    # Emulate previously persisted unknown dates without changing source inputs.
    conn.execute(
        m.periods.update()
        .where(m.periods.c.activity_id == aid, m.periods.c.kind == "participation")
        .values(start_date=None, end_date=None, data={"source_id": "B5"})
    )
    before = list(
        conn.execute(
            sa.select(m.periods).where(m.periods.c.activity_id == aid)
        ).mappings()
    )
    inputs = [prepare_input(c)["input_hash"] for c in load_contexts(conn, [nid])]
    plan, _ = plan_activity(conn, aid)
    assert plan["changes"]
    assert (
        list(
            conn.execute(
                sa.select(m.periods).where(m.periods.c.activity_id == aid)
            ).mappings()
        )
        == before
    )
    with pytest.raises(RuntimeError), conn.begin_nested():
        assert apply_activity(conn, aid)["applied"]
        raise RuntimeError("rollback")
    assert (
        list(
            conn.execute(
                sa.select(m.periods).where(m.periods.c.activity_id == aid)
            ).mappings()
        )
        == before
    )
    execute = conn.execute

    def fail_insert(statement, *args, **kwargs):
        if getattr(statement, "is_insert", False) and statement.table is m.periods:
            raise RuntimeError("injected period insertion failure")
        return execute(statement, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(conn, "execute", fail_insert)
        with pytest.raises(RuntimeError, match="injected"):
            apply_activity(conn, aid)
    assert (
        list(
            conn.execute(
                sa.select(m.periods).where(m.periods.c.activity_id == aid)
            ).mappings()
        )
        == before
    )
    assert apply_activity(conn, aid)["applied"]
    assert not apply_activity(conn, aid)["applied"]
    assert [
        prepare_input(c)["input_hash"] for c in load_contexts(conn, [nid])
    ] == inputs
    with pytest.raises(PermissionError):
        apply_activity(conn, aid, read_only=True)
