from copy import deepcopy
from datetime import UTC, datetime

import pytest
import sqlalchemy as sa
from test_summary_apply import HTML, reimport
from test_summary_apply import summary_db as summary_db

from app import models as m
from app.discovery import record_import
from app.periods import (
    FIXED_NOW,
    TAIPEI,
    activity_state,
    database_timeline,
    database_timelines,
    date_range,
    period_text,
)
from app.qa_evidence import evidence
from app.routine_store import needs_review, rebuild, save, state, validate
from app.routine_times import dates, effective, match_activity, ranges, sections


def test_fanatic_times():

    page = date_range(
        {"text": "活動日期： 12/31 ~ 1/26"},
        ["2026", "2027"],
        {"start": {"date": "2026-12-01"}, "end": {"date": "2027-04-06"}},
    )
    html = BOSS
    match = match_activity("狂信者的資格", "新BOSS－貝蘿娜", page, [announcement(html)])
    result = effective(page, match, None)
    assert "00:00" in period_text(result)
    assert "23:59" in period_text(result)


NOTICE = "https://maplestory.beanfun.com/bulletin?bid=84598"
LINE = "重複擊破活動時間：2026/12/31(四)00:00 ~ 2027/01/26(二)23:59"
BOSS = (
    "<p>【新BOSS - 貝蘿娜】NEW!!</p>"
    f"<p>{LINE}</p>"
    "<p>限時搶先擊破活動時間：2027/01/07(四)19:00 ~ 2027/01/12(二)23:59</p>"
    "<p>12/31 早上9點才會開放BOSS前置任務。</p>"
)
ACTIVITY = HTML.replace("Alpha", "狂信者的資格").replace(
    "2026/01/01 ~ 2026/12/31", "2026/12/31 ~ 2027/01/26", 2
)


def seed(conn, nid):
    reimport(conn, ACTIVITY)
    conn.execute(
        m.notices.update().where(m.notices.c.id == nid).values(title="新BOSS－貝蘿娜")
    )
    return conn.scalar(
        sa.select(m.activities.c.id).where(m.activities.c.title == "狂信者的資格")
    )


def routine(conn, html=BOSS, url=NOTICE, day="2026/12/30"):
    return record_import(
        conn,
        url,
        FIXED_NOW,
        {
            "title": "新楓之谷《1230(三)OVERDRIVE例行維護開機公告》",
            "html": html,
            "date": day,
        },
        None,
        None,
    )


def test_import_and_timeline(summary_db):
    conn, nid, *_ = summary_db
    aid = seed(conn, nid)
    assert aid
    routine(conn)
    assert state(conn, aid)
    assert not any(r["changed"] for r in rebuild(conn, apply=True))
    value = database_timeline(conn, aid)["participation"]
    assert "23:59" in period_text(value)
    assert database_timelines(conn)[aid, None]["participation"] == value
    view = state(conn, aid)
    save(conn, aid, view, "page")
    assert "23:59" not in period_text(database_timeline(conn, aid)["participation"])


def page(text="2026/12/31 ~ 2027/01/26"):
    return date_range({"text": text}, [])


def announcement(html):
    return {"url": NOTICE, "sections": sections(html)}


def test_real_sections_and_unrelated_sentences():
    match = match_activity(
        "狂信者的資格", "新BOSS－貝蘿娜", page(), [announcement(BOSS)]
    )
    assert match["original"] == [LINE]
    assert len(match["supplements"]) == 2
    assert match["supplements"][-1].startswith("12/31")
    assert match["heading"].endswith("NEW!!") and LINE in match["lines"]
    assert match_activity("擊破", "新BOSS", page(), [announcement(BOSS)]) is None
    assert not match_activity(
        "新BOSS－貝蘿娜", "", page("2027/01/01 ~ 2027/01/25"), [announcement(BOSS)]
    )
    assert not match_activity(
        "新BOSS－貝蘿娜", "", page(), [announcement("<p>三、商城更新</p>" + BOSS)]
    )
    assert not match_activity(
        "狂信者的資格",
        "新BOSS－貝蘿娜",
        page(),
        [announcement(BOSS.replace(LINE, "一、系統更新"))],
    )


def test_real_82575_80979_format_and_incomplete_periods():
    html = (
        "<p>【要不要一起上學？】</p>"
        "<p>活動時間：2026/08/26(三)維護後 ~2026/09/08(二)23:59</p>"
    )
    term = page("2026/08/26 ~ 2026/09/08")
    match = match_activity("要不要一起上學", "", term, [announcement(html)])
    assert "維護後 ～ 09/08 23:59" in period_text(effective(term, match, None))
    assert not match_activity(
        "要不要一起上學",
        "",
        term,
        [announcement(html.replace("~2026/09/08(二)23:59", "~~~"))],
    )
    old = (
        "<p>【幻影降臨之夜】NEW!</p>"
        "<p>活動時間：2026/06/24(三)維護後 ~ 2026/09/08(二)23:59</p>"
    )
    assert not match_activity("個別活動", "幻影降臨之夜", term, [announcement(old)])
    assert match_activity(
        "要不要一起上學", "", term, [announcement(old), announcement(html)]
    )
    assert not match_activity(
        "要不要一起上學", "", term, [announcement(html.replace("活動時間", "移民時間"))]
    )
    for item in (
        {},
        {"end": term["end"]},
        {**term, "permanent": True},
        {**term, "recurrence": True},
        {**term, "recurrence_pending": True},
    ):
        assert not match_activity("要不要一起上學", "", item, [announcement(html)])


def test_combined_titles_precise_page_utc_and_method_scope():
    html = (
        "<p>【究極燃燒MAX & 究極燃燒MAX安可】</p>"
        "<p>活動時間：2026/12/02(三)維護後 ~ 2027/04/06(二)23:59</p>"
    )
    span = page("2026/12/02 ~ 2027/04/06")
    for title in ("究極燃燒ＭＡＸ", "究極燃燒max安可"):
        found = match_activity(title, "", span, [announcement(html)])
        assert found["scope"] == "own"
        assert "維護後" in period_text(effective(span, found, None))
        local = page("2026/12/02 09:45 ~ 2027/04/06")
        assert "09:45" in period_text(effective(local, found, None))
        other = page("2026/12/02 ~ 2027/01/12")
        assert effective(other, found, None) is other
    assert not match_activity("究極燃燒", "", span, [announcement(html)])
    assert not match_activity(
        "究極燃燒MAX",
        "",
        span,
        [
            announcement(
                html.replace("2026/12/02", "2025/12/02").replace(
                    "2027/04/06", "2026/04/06"
                )
            )
        ],
    )
    value = effective(
        page(),
        match_activity("狂信者的資格", "新BOSS－貝蘿娜", page(), [announcement(BOSS)]),
        None,
    )
    assert value["start"]["exact"] == int(
        datetime(2026, 12, 30, 16, tzinfo=UTC).timestamp() * 1000
    )
    assert (
        activity_state({"participation": value}, datetime(2026, 12, 31, tzinfo=TAIPEI))
        == "進行中"
    )
    assert (
        activity_state({"participation": value}, datetime(2027, 1, 1, tzinfo=TAIPEI))
        == "進行中"
    )


WAVES = (
    "<p>【動量通行證PLUS】</p>"
    "<p>第1波活動時間：2026/12/02(三)維護後 ~ 2027/01/12(二)23:59</p>"
    "<p>第2波活動時間：2027/01/13(三)維護後 ~ 2027/04/06(二)23:59</p>"
)


def test_two_waves_all_or_none():
    first = page("2026/12/02 ~ 2027/01/12")
    second = page("2027/01/13 ~ 2027/02/23")
    base = {
        "phases": [first, second],
        "phase_rule": "v2",
        "start": first["start"],
        "end": second["end"],
    }

    def find(text):
        return match_activity("動量通行證PLUS", "", base, [announcement(text)])

    assert not find(WAVES.split("第2波")[0])
    assert not match_activity("動量通行證PLUS", "", first, [announcement(WAVES)])
    assert not match_activity("活動", "動量通行證PLUS", base, [announcement(WAVES)])
    mismatch = find(WAVES)
    assert mismatch["status"] == "different"
    assert effective(base, mismatch, None) is base
    assert mismatch["routine"][1]["end"]["date"] == "2027-04-06"
    same = find(WAVES.replace("2027/04/06", "2027/02/23"))
    result = effective(base, same, None)
    assert period_text(result).count("23:59") == 2
    chosen = effective(
        base,
        mismatch,
        {"selected": mismatch["routine"], "origin": mismatch, "source": "routine"},
    )
    assert "04/06 23:59" in period_text(chosen)
    assert chosen["end"]["date"] == "2027-04-06"
    for text in ("2027-01-12 23:59", "2027-01-13 00:00"):
        when = datetime.fromisoformat(text).replace(tzinfo=TAIPEI)
        assert (
            activity_state({"participation": chosen}, when.astimezone(UTC)) == "進行中"
        )
    assert "01/12" in period_text(first)
    overlap = deepcopy(mismatch["routine"])
    overlap[1]["start"] = overlap[0]["end"]
    with pytest.raises(ValueError):
        validate(overlap)


def test_confirmation_history_stale_guard_and_restore(summary_db):
    c, nid, *_ = summary_db
    aid = seed(c, nid)
    routine(c)
    view = state(c, aid)
    assert view["evidence"]["notice"]["url"] == NOTICE
    assert save(c, aid, view, "routine") == 1
    with pytest.raises(ValueError):
        save(c, aid, view, "routine")
    stored = database_timeline(c, aid)["participation"]
    routine(c, BOSS + "<p> </p>", NOTICE[:-1] + "9")
    assert not state(c, aid)["review"]
    routine(c, BOSS.replace("23:59", "22:30"), NOTICE[:-1] + "9")
    changed = state(c, aid)
    assert changed["review"]
    assert database_timeline(c, aid)["participation"] == stored
    assert save(c, aid, changed, "keep") == 2
    assert not state(c, aid)["review"]
    assert database_timeline(c, aid)["participation"] == stored
    manual = ranges(page("2026/12/31 01:00 ~ 2027/01/25 23:59"))
    save(c, aid, state(c, aid), "manual", manual=manual)
    assert "01:00" in period_text(database_timeline(c, aid)["participation"])
    routine(c, "<p>【新BOSS - 貝蘿娜】</p>", NOTICE[:-1] + "9")
    assert "01:00" in period_text(database_timeline(c, aid)["participation"])
    save(c, aid, state(c, aid), "auto")
    assert not state(c, aid)["choice"]
    assert "23:59" in period_text(database_timeline(c, aid)["participation"])
    assert c.scalar(sa.select(sa.func.count()).select_from(m.routine_choices)) == 4


def test_retry_after_failed_refresh_and_no_extra_writes(summary_db, monkeypatch):
    from app import routine_store

    c, nid, *_ = summary_db
    aid = seed(c, nid)
    before = database_timelines(c)
    contexts = evidence(c, activity_id=aid)
    with monkeypatch.context() as patch:

        def fail(*args, **kwargs):
            c.execute(m.routine_matches.delete())
            raise RuntimeError("stop matching")

        patch.setattr(routine_store, "rebuild", fail)
        routine(c)
        assert state(c, aid) is None
    assert database_timelines(c) == before
    assert contexts == evidence(c, activity_id=aid)
    routine(c)
    assert state(c, aid)
    old = state(c, aid)
    with monkeypatch.context() as patch:
        patch.setattr(routine_store, "rebuild", fail)
        routine(c, BOSS.replace("23:59", "23:58"))
    assert state(c, aid) == old
    routine(c, BOSS.replace("23:59", "23:58"))
    assert "23:58" in period_text(database_timeline(c, aid)["participation"])
    projected = database_timelines(c)
    for key, prior in before.items():
        current = projected[key]
        assert {k: v for k, v in current.items() if k != "participation"} == {
            k: v for k, v in prior.items() if k != "participation"
        }
        if key[0] != aid or dates(ranges(prior["participation"])) != dates(
            ranges(before[aid, None]["participation"])
        ):
            assert current == prior
        else:
            assert "23:58" in period_text(current["participation"])


def test_answer_evidence_retains_official_text(summary_db):
    c, nid, *_ = summary_db
    aid = seed(c, nid)
    raw = evidence(c, activity_id=aid)
    assert raw
    routine(c)
    blocks = evidence(c, activity_id=aid)[0]["blocks"]
    assert blocks[1:] == raw[0]["blocks"]
    assert LINE in blocks[0]["text"] and NOTICE in blocks[0]["text"]
    assert blocks[0]["time_reference"]["url"] == NOTICE
    save(
        c,
        aid,
        state(c, aid),
        "manual",
        manual=ranges(page("2026/12/31 01:00 ~ 2027/01/25 23:59")),
    )
    answer = evidence(c, activity_id=aid)[0]["blocks"][0]["text"]
    assert "維護者確認的時間" in answer and "01:00" in answer
    assert NOTICE not in answer


def test_0033_compatibility_and_refuse_downgrade(summary_db, settings):
    from alembic import command
    from fastapi.testclient import TestClient

    from app.main import create_app, search_connection

    c, nid, config, _ = summary_db
    aid = seed(c, nid)
    command.downgrade(config, "0033")
    try:
        routine(c)
        baseline = database_timelines(c)
        app = create_app(settings, clock=lambda: FIXED_NOW)
        app.dependency_overrides[search_connection] = lambda: c
        with TestClient(app) as client:
            for url in [
                "/",
                "/qa",
                "/admin",
                "/calendar",
                f"/activities/{aid}",
                "/api/search",
            ]:
                assert client.get(url).status_code == 200
    finally:
        command.upgrade(config, "head")
    assert rebuild(c)[0]["changed"]
    assert database_timelines(c) == baseline
    rebuild(c, apply=True)
    save(c, aid, state(c, aid), "page")
    with pytest.raises(ValueError, match="Preserve"):
        command.downgrade(config, "0033")


def test_comparison_rules():
    baseline = {
        "page": ranges(page()),
        "routine": ranges(page(LINE.replace("(四)", " ").replace("(二)", " "))),
    }
    decision = {"baseline": baseline, "source": "routine"}
    for key in ("routine", "page"):
        other = deepcopy(baseline)
        other[key][0]["end"]["date"] = "2027-01-25"
        assert needs_review(other, decision)
    other = deepcopy(baseline)
    other["page"] = deepcopy(baseline["routine"])
    assert not needs_review(other, decision)
    other["routine"][0]["end"]["exact"] -= 60000
    assert needs_review(other, decision)
    assert not needs_review({"page": baseline["page"]}, decision)


def test_method_inheritance_claims_effects_and_existing_times():
    base = page()
    match = match_activity("狂信者的資格", "新BOSS－貝蘿娜", base, [announcement(BOSS)])
    custom = page("2026/12/31 12:15 ~ 2027/01/26")
    assert "12:15" in period_text(effective(custom, match, None))
    assert "23:59" in period_text(effective(custom, match, None))
    different = page("2027/01/07 ~ 2027/01/12")
    assert effective(different, match, None) is different
    assert (
        effective(different, match, {"source": "page", "selected": ranges(base)})
        is different
    )
    assert effective({}, match, None) == {}
    assert "00:00" not in period_text(base)


def test_later_announcement_and_page_version(summary_db):
    conn, nid, *_ = summary_db
    aid = seed(conn, nid)
    routine(conn, day="")
    assert state(conn, aid) is None
    routine(conn, BOSS + "<p>更新</p>")
    other = NOTICE[:-1] + "7"
    routine(conn, BOSS.replace("23:59", "21:01"), other)
    assert LINE in state(conn, aid)["evidence"]["original"]
    routine(conn, BOSS.replace("23:59", "21:02"), NOTICE[:-1] + "9")
    assert "21:02" in period_text(database_timeline(conn, aid)["participation"])
    save(conn, aid, state(conn, aid), "page")
    old = state(conn, aid)
    reimport(conn, ACTIVITY.replace("2027/01/26", "2027/01/25"))
    assert state(conn, aid)["review"]
    assert state(conn, aid)["choice"] == old["choice"]
    assert "01/26" in period_text(database_timeline(conn, aid)["participation"])
    with pytest.raises(ValueError):
        save(conn, aid, old, "auto")
    save(conn, aid, state(conn, aid), "auto")
    assert "01/25" in period_text(database_timeline(conn, aid)["participation"])


def test_manual_empty_precision_and_no_invalid_history(summary_db):
    conn, nid, *_ = summary_db
    aid = seed(conn, nid)
    routine(conn)
    current = state(conn, aid)
    for invalid in (
        [],
        [{}],
        [{"start": {}, "end": {}}],
        [{**ranges(page())[0], "end": {"date": "2027-02-30"}}],
    ):
        with pytest.raises(ValueError):
            save(conn, aid, current, "manual", manual=invalid)
    assert current == state(conn, aid)
    manual = ranges(page("2026/12/31 03:00 ~ 2027/01/26 22:00"))
    manual[0]["after_maintenance"] = True
    save(conn, aid, current, "manual", manual=manual)
    text = period_text(database_timeline(conn, aid)["participation"])
    assert "03:00" not in text and "維護後" in text
    save(conn, aid, state(conn, aid), "manual", manual=ranges(page()))
    assert "時刻未載明" in period_text(database_timeline(conn, aid)["participation"])


def test_choice_after_failed_import_match(summary_db, monkeypatch):
    from app import routine_store

    conn, nid, *_ = summary_db
    aid = seed(conn, nid)
    routine(conn)
    save(conn, aid, state(conn, aid), "routine")
    old = state(conn, aid)

    def fail(*args, **kwargs):
        raise RuntimeError("matching failed")

    with monkeypatch.context() as patch:
        patch.setattr(routine_store, "rebuild", fail)
        reimport(conn, ACTIVITY.replace("2027/01/26", "2027/03/02"))
    assert state(conn, aid) == old
    assert "01/26 23:59" in period_text(database_timeline(conn, aid)["participation"])
    current = database_timelines(conn, official_only=True)
    parent = current[aid, None]["participation"]
    assert parent["end"]["date"] == "2027-03-02"
    mid = next(
        mid
        for (activity, mid), value in current.items()
        if activity == aid and mid and ranges(value["participation"]) == ranges(parent)
    )
    method = database_timeline(conn, aid, mid)
    assert "01/26 23:59" in period_text(method["participation"])
    rebuild(conn, apply=True)
    assert state(conn, aid)["review"]
    assert "01/26 23:59" in period_text(database_timeline(conn, aid)["participation"])


def test_failed_refresh_keeps_choice_for_current_activity_and_inherited_methods():
    from types import SimpleNamespace

    from app.routine_store import project

    base = {
        "phases": [page("2026/12/02 ~ 2027/01/12"), page("2027/01/13 ~ 2027/02/23")],
        "phase_rule": "v2",
    }
    title = WAVES.split("【")[1].split("】")[0]
    match = match_activity(title, "", base, [announcement(WAVES)])
    choice = {"source": "routine", "origin": match, "selected": match["routine"]}
    changed = deepcopy(base)
    changed["phases"][1] = page("2027/01/13 ~ 2027/03/02")
    values = {
        ("a", None): {"participation": changed},
        ("a", "same"): {"participation": deepcopy(changed)},
        ("a", "own"): {"participation": base},
    }
    project(values, {"a": SimpleNamespace(evidence=match, decision=choice)})
    for mid in (None, "same"):
        assert ranges(values["a", mid]["participation"]) == choice["selected"]
    assert "confirmed_time" not in values["a", "own"]["participation"]
    assert effective(changed, {**match, "status": "same"}, None) is changed


def test_mcp_public_periods(summary_db):
    from app.mcp_data import get_activity

    conn, nid, *_ = summary_db
    aid = seed(conn, nid)
    routine(conn)
    result = get_activity(conn, aid, now=FIXED_NOW)
    assert any("23:59" in p["text"] for p in result["periods"])
    for scope in [result, *result["methods"]]:
        assert all("confirmed_time" not in p for p in scope["periods"])


def test_preview_tables_original_material_and_current_outputs(summary_db):
    from app.calendar_export import export_activities, export_calendar
    from app.calendar_export_display import present_export
    from app.infographic import project_infographic
    from app.mcp_data import get_activity
    from app.notes import activity_note
    from app.reward_class_rollout import rows_sha
    from app.summary_jobs import inventory

    conn, nid, *_ = summary_db
    aid = seed(conn, nid)
    routine(conn)

    def checksums():
        return {
            t.name: rows_sha(conn.execute(sa.select(t)).mappings().all())
            for t in m.metadata.sorted_tables
            if t not in (m.routine_matches, m.routine_choices)
        }

    before = checksums()
    summaries = inventory(conn)
    assert conn.scalar(sa.select(sa.func.count()).select_from(m.periods))
    assert conn.scalar(sa.select(sa.func.count()).select_from(m.source_snapshots))
    assert conn.scalar(sa.select(sa.func.count()).select_from(m.activity_versions))
    assert "23:59" in str(get_activity(conn, aid, now=FIXED_NOW))
    note = activity_note(
        conn, aid, now=FIXED_NOW, for_infographic=True, for_display=True
    )

    def calendar():
        value = database_timeline(conn, aid)
        record = {
            "activity_id": aid,
            "activity_title": note["title"],
            "notice_id": nid,
            "notice_title": "新BOSS－貝蘿娜",
            "timeline": value,
            "methods": [],
            "official_url": note["official_url"],
        }
        activities = export_activities([record])
        bounds = {"start": None, "end": None, "error": ""}
        rows = present_export(activities, {}, bounds, now=FIXED_NOW)["rows"]
        assert rows[0]["date_label"] == "2026/12/31 開始・2027/1/26 截止"
        return export_calendar(activities, FIXED_NOW, "http://testserver", {})

    assert project_infographic(note, {})["date"] == "12/31 到 1/26　共 27 天"
    enriched = calendar()
    save(conn, aid, state(conn, aid), "page")
    original = calendar()
    assert enriched != original
    assert [r for r in enriched.splitlines() if r.startswith("UID:")] == [
        r for r in original.splitlines() if r.startswith("UID:")
    ]
    assert summaries == inventory(conn)
    save(conn, aid, state(conn, aid), "auto")
    assert calendar() == enriched
    assert before == checksums()


def test_preview_without_discovery_and_inherited_reads(summary_db):
    from test_player_qa import FakeChat, answer, service

    from app.calendar import calendar_month
    from app.home import date_label
    from app.overview import activity_deadline, deadline_text
    from app.search import search_catalog

    conn, nid, *_ = summary_db
    aid = seed(conn, nid)
    baseline = database_timelines(conn)
    routine(conn)
    original = state(conn, aid)["evidence"]
    conn.execute(m.routine_matches.delete())
    assert any(r["changed"] for r in rebuild(conn))
    assert baseline == database_timelines(conn)
    rebuild(conn, apply=True)
    assert original == state(conn, aid)["evidence"]
    values = database_timelines(conn)
    now = datetime(2027, 1, 26, 19, tzinfo=TAIPEI)
    row = next(r for r in search_catalog(conn, "", now=now) if r["activity_id"] == aid)
    assert "23:59" in row["participation_text"]
    assert "23:59" in deadline_text(activity_deadline(row))
    assert date_label(row) == "01/26"
    assert date_label({**row, "state": "尚未開始"}) == "12/31 開始"
    month = calendar_month(conn, "2027-01", now=now)
    assert any(
        "23:59" in x["source_text"] and x["activity_id"] == aid
        for x in month["days"]["2027-01-26"]
    )
    context = evidence(conn, activity_id=aid)
    block = context[0]["blocks"][0]
    model = FakeChat(outputs=[answer([block["id"]])], calls=[])
    result = service(model, context).answer("參加期間到何時？")
    messages, _ = model.calls[0]
    assert "23:59" in messages[1].content
    assert result["citations"][0]["time_reference"]["url"] == NOTICE
    assert "23:59" in period_text(values[aid, None]["participation"])
    for key, old in baseline.items():
        if key[0] != aid:
            continue
        assert values[key]["claim"] == old["claim"]
        assert values[key]["opening"] == old["opening"]
        assert values[key]["effect"] == old["effect"]


def test_actual_two_wave_selection_and_auto_after_recalculation():
    from test_infographic import synthetic_note

    from app.infographic import project_infographic

    base = {
        "phases": [page("2026/12/02 ~ 2027/01/12"), page("2027/01/13 ~ 2027/02/23")],
        "phase_rule": "v2",
    }
    title = WAVES.split("【")[1].split("】")[0]
    found = match_activity(title, "", base, [announcement(WAVES)])
    assert found["status"] == "different"
    assert effective(base, found, None) == base
    item = effective(
        base,
        found,
        {"source": "routine", "origin": found, "selected": found["routine"]},
    )
    assert "04/06 23:59" in period_text(item)
    assert "02/23" not in period_text(item)
    assert item["time_source"].count("活動時間") == 2
    note = synthetic_note()
    note["periods"] = [{"kind": "participation", "text": period_text(item)}]
    assert project_infographic(note, {})["date"] == "12/2 到 1/12、1/13 到 4/6"


def test_candidate_priority_partial_titles_and_varying_claims():
    value = page("2026/12/31 11:20 ~ 2027/01/26")
    name = BOSS.split("【")[1].split("】")[0]
    other = LINE.split("：")[1]
    section = announcement(BOSS + f"<p>【參加條件】</p><p>活動時間：{other}</p>")
    assert match_activity("參加條件", name, value, [section])["scope"] == "own"
    assert not match_activity(
        "自己的活動",
        name,
        value,
        [announcement(BOSS.replace("2027/01/26", "2027/01/25"))],
    )
    own = match_activity(
        name, "", value, [announcement(BOSS.replace("2027/01/26", "2027/01/25"))]
    )
    assert not own
    assert not match_activity(
        name,
        "",
        value,
        [
            announcement(
                BOSS.replace("2026/12/31", "2024/12/31").replace(
                    "2027/01/26", "2025/01/26"
                )
            )
        ],
    )
    new = announcement(BOSS.replace("2027/01/26", "2027/01/25"))
    assert (
        match_activity(name, "", value, [new, announcement(BOSS)])["status"] == "same"
    )
    tricky = announcement(
        BOSS.replace("23:59", "19:30").replace(LINE.split("：")[0], "活動時間")
    )
    assert "19:30" in period_text(
        effective(value, match_activity(name, "", value, [tricky]), None)
    )


def test_empty_old_sources_and_repeat_save_have_no_side_effects(summary_db):
    from app import routine_store

    c, nid, *_ = summary_db
    aid = seed(c, nid)
    routine(c)
    inactive = state(c, aid)
    assert inactive["evidence"]["notice"]["number"] == int(NOTICE.split("=")[1])
    registry = m.notice_registry
    c.execute(
        registry.update()
        .where(registry.c.notice_id == inactive["evidence"]["notice"]["id"])
        .values(snapshot_id=None)
    )
    assert routine_store.notices(c) == []
    rebuild(c, apply=True)
    assert state(c, aid) is None
    assert "23:59" not in period_text(database_timeline(c, aid)["participation"])
    routine(c, BOSS.replace("23:59", "21:30"))
    choice = state(c, aid)
    with pytest.raises(ValueError):
        save(c, aid, inactive, "page")
    save(c, aid, choice, "routine")
    saved = database_timeline(c, aid)["participation"]
    routine(c, "<p>【新BOSS－貝蘿娜】</p>")
    assert not state(c, aid)["review"]
    assert database_timeline(c, aid)["participation"] == saved
    assert saved["time_source"].endswith(LINE.replace("23:59", "21:30"))
    save(c, aid, state(c, aid), "auto")
    assert "21:30" not in period_text(database_timeline(c, aid)["participation"])


def test_raw_inputs_recovery_earlier_phase_and_midnight():
    from app.routine_store import manual_times

    for invalid in [[{}], [{"start": {"date": "2026-12-02"}}]]:
        with pytest.raises(ValueError):
            manual_times(invalid)
    for bad in [page("2026/12/31 09:00 ~ 2026/12/31 08:00")]:
        with pytest.raises(ValueError):
            validate(ranges(bad))
    start = datetime(2026, 12, 31, tzinfo=TAIPEI)
    end = datetime(2027, 1, 26, 23, 59, tzinfo=TAIPEI)
    term = page()
    match = match_activity(
        BOSS.split("【")[1].split("】")[0], "", term, [announcement(BOSS)]
    )
    p = effective(term, match, None)
    assert p["start"]["exact"] == int(start.timestamp() * 1000)
    assert p["end"]["exact"] == int(end.timestamp() * 1000)
    assert dates(ranges(p)) == dates(ranges(term))
