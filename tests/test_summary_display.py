"""org-v2 display keeps complete facts while projecting official tables."""

from copy import deepcopy

import pytest
import sqlalchemy as sa
from test_note_display import fact, note_with, render, source
from test_summary_apply import (
    HTML,
    groups,
    records,
    reimport,
)
from test_summary_apply import (
    summary_db as summary_db,
)

from app import models as m
from app.corrections import append_version
from app.note_display import present_note, rule_eligibility
from app.note_fields import AGENT_LABELS
from app.notes import activity_note
from app.periods import FIXED_NOW
from app.summary_apply import apply_activity


def table(sid, rows=10):
    value = source(sid)
    value["kind"] = "table"
    value["structure"]["cells"].extend([[{"text": str(i)}] for i in range(rows - 1)])
    return value


def table_fact(i, kind="reward", sources=None, **extra):
    sources = sources or [table("T")]
    return fact(
        str(i),
        AGENT_LABELS[kind],
        kind=kind,
        evidences=sources,
        evidence=sources[0],
        **extra,
    )


@pytest.mark.parametrize("count", [5, 6])
def test_all_tables_preserve_json_and_originals_without_threshold(count):
    note = note_with([table_fact(i) for i in range(count)], org_summary=True)
    before = deepcopy(note)
    page = render(note, ["T"])
    assert len(page.select(".summary-table")) == 1
    assert len(page.select(".note-fact")) == 0
    assert "見下方官方表格" not in page.get_text()
    assert not page.select(".fact-label")
    assert len(page.select('.method-originals [data-source-id="T"]')) == 1
    assert note == before


def test_mixed_citations_are_hidden_except_protected_kinds():
    t, u = table("T", 41), table("U", 40)
    text = {**source("P"), "kind": "paragraph"}
    facts = [table_fact(i, sources=[u, t]) for i in range(6)]
    facts += [table_fact("mixed", sources=[t, text])]
    facts += [
        table_fact(k, k, [t])
        for k in (
            "limits",
            "steps",
            "uncertain",
            "eligibility",
            "payment",
            "overview",
            "unit",
        )
    ]
    note = note_with(facts, org_summary=True)
    view = present_note(note, ["T", "P", "U"])["methods"]["method"]
    assert [v["source"]["source_id"] for v in view["tables"]] == ["T", "U"]
    page = render(note, ["T", "P", "U"])
    assert [len(d.select("tr")) for d in page.select(".summary-table")] == [41, 40]
    assert not page.select(".summary-table tr[hidden]")
    cell = page.select_one(".summary-table th")
    assert cell["rowspan"] == "3" and cell["colspan"] == "2"
    assert not page.select(".summary-table script")
    visible = {f["data-fact-id"] for f in page.select(".note-fact")}
    assert visible == {
        "limits",
        "uncertain",
        "payment",
    }
    assert "〔同格〕" not in page.get_text()


@pytest.mark.parametrize("org", [False, True])
def test_manual_values_and_legacy_summaries_are_not_hidden(org):
    facts = [table_fact(i, "rewardQuantity") for i in range(6)]
    facts.append(table_fact("manual", manual=True))
    page = render(note_with(facts, org_summary=org))
    assert page.select_one('[data-fact-id="manual"] .badge').text == "個人修正"
    assert len(page.select(".summary-table")) == int(org)
    assert len(page.select(".note-fact")) == (1 if org else 7)


def test_all_table_kinds_and_personal_replacement_threshold():
    facts = [
        table_fact(i, kind)
        for i, kind in enumerate(
            ("reward", "rewardQuantity", "rewardChance", "condition", "costs", "reward")
        )
    ]
    note = note_with(facts, org_summary=True)
    assert len(render(note).select(".note-fact")) == 0
    # Six eligible automatic facts still trigger tables when one field is corrected.
    note["methods"][0]["facts"] = facts[1:5] + [fact("edit", "獎勵", manual=True)]
    note["methods"][0]["table_fact_count"] = 6
    page = render(note)
    assert len(page.select(".summary-table")) == 1
    assert not any(
        dt.text == "獎勵" and "見下方官方表格" in dt.find_next_sibling().text
        for dt in page.select("dt")
    )


@pytest.mark.parametrize("images", [False, True])
@pytest.mark.parametrize("status", [None, "no_text", "generated"])
def test_image_and_empty_messages(images, status):
    note = note_with(
        [],
        org_summary=status is not None,
        summary_status=status,
        summary_pending=True,
        has_images=images,
    )
    text = render(note).get_text()
    assert ("部分內容可能在圖片中" in text) == images
    assert ("官方公告沒有這個項目的其他說明。" in text) == (
        status == "no_text" and not images
    )
    assert ("活動摘要尚未完成" in text) == (status != "no_text")


def test_numbered_eligibility_stops_at_first_other_line_and_deduplicates():
    sources = [
        {**source(str(i)), "text": line}
        for i, line in enumerate(
            (
                "活動資格：",
                "(1) 角色達200級",
                "（2） 完成任務",
                "※ 其他說明",
                "(3) 不屬資格",
            )
        )
    ]
    eligibility = rule_eligibility(sources)
    assert eligibility["text"] == "活動資格：\n(1) 角色達200級\n（2） 完成任務"
    note = note_with(
        [
            fact("duplicate", "參加資格", "角色達200級", kind="eligibility"),
            fact("other", "參加資格", "需要特別通行證", kind="eligibility"),
        ],
        rule_sources=sources,
    )
    before = deepcopy(note)
    page = render(note)
    assert not page.select('[data-fact-id="duplicate"]')
    # Common qualifications move to the header; the distinct fact stays visible.
    assert page.get_text().count("需要特別通行證") == 1
    header = page.select_one("dl.activity-meta")
    qualification = header.select_one('.summary-row[data-label="活動資格"]')
    assert qualification.select_one("dt").text == "活動資格："
    assert qualification.select_one("dd").text == (
        "(1) 角色達200級\n（2） 完成任務；需要特別通行證"
    )
    assert header.get_text().count("資格") == 1
    assert "※ 其他說明" not in header.text
    assert "(3) 不屬資格" not in header.text
    assert note == before
    line = {**source("single"), "text": "活動資格：每個帳號"}
    assert rule_eligibility([line])["text"] == line["text"]


@pytest.mark.database
def test_note_resolves_current_summary_and_correction_aliases(summary_db):
    conn, nid, *_ = summary_db
    contexts, rows = records(conn, nid)
    for aid, values in groups(rows).items():
        apply_activity(conn, aid, values, FIXED_NOW)
    context = next(c for c in contexts if c["method_name"] == "Alpha")
    aid, mid = context["activity_id"], context["method_id"]
    note = activity_note(conn, aid, now=FIXED_NOW, for_display=True, for_manage=True)
    method = next(v for v in note["methods"] if v["id"] == mid)
    assert method["facts"][0]["label"] == "獎勵"
    assert len(method["facts"][0]["evidences"]) == 2
    management = next(v for v in note["management"]["methods"] if v["id"] == mid)
    reward = next(f for f in management["fields"] if f["key"] == "rewards")
    assert reward["current"]["facts"] == ["測試幣"]
    for field, value in [("rewards", "我的獎勵"), ("probability", "我的機率")]:
        append_version(conn, aid, mid, field, "save", value, {}, "Alpha")
    note = activity_note(conn, aid, now=FIXED_NOW, for_display=True)
    method = next(v for v in note["methods"] if v["id"] == mid)
    assert [f["text"] for f in method["facts"]] == ["我的獎勵", "我的機率"]
    assert [f["label"] for f in method["facts"]] == ["獎勵", "取得性質／機率"]
    reimport(conn, HTML.replace("測試幣十枚", "測試幣十一枚"))
    note = activity_note(conn, aid, now=FIXED_NOW, for_display=True)
    method = next(v for v in note["methods"] if v["id"] == mid)
    assert method["summary_pending"] and not method["org_summary"]
    assert conn.scalar(sa.select(sa.func.count()).select_from(m.method_summaries)) > 0


@pytest.mark.database
def test_select_count_is_independent_of_method_count(summary_db):
    conn, nid, *_ = summary_db
    _, rows = records(conn, nid)
    for aid, values in groups(rows).items():
        apply_activity(conn, aid, values, FIXED_NOW)
    counts = []

    def capture(conn, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith("SELECT"):
            counts.append(statement)

    sa.event.listen(conn, "before_cursor_execute", capture)
    try:
        values = []
        for aid in groups(rows):
            counts.clear()
            activity_note(conn, aid, now=FIXED_NOW, for_display=True)
            values.append(len(counts))
        assert len(set(values)) == 1
    finally:
        sa.event.remove(conn, "before_cursor_execute", capture)


@pytest.mark.database
def test_table_projection_does_not_change_api_facts_or_select_count(summary_db):
    from fastapi.testclient import TestClient

    from app.config import Settings
    from app.main import create_app, search_connection

    conn, nid, *_ = summary_db
    table_html = (
        "<table><tr><th>分類</th><th>獎勵</th></tr>"
        + "".join(f"<tr><td>{i}</td><td>獎勵{i}</td></tr>" for i in range(10))
        + "</table>"
    )
    reimport(
        conn,
        HTML.replace(
            "完成任務可領取測試幣十枚</p>", "完成任務可領取測試幣十枚</p>" + table_html
        ),
    )
    contexts, rows = records(conn, nid)
    context = next(c for c in contexts if c["method_name"] == "Alpha")
    row = next(r for r in rows if r["method_id"] == context["method_id"])
    tid = next(b["id"] for b in context["blocks"] if b["kind"] == "table")
    facts = [
        {"kind": "reward", "text": f"獎勵{i}", "block_ids": [tid]} for i in range(6)
    ]
    row["facts"] = facts
    row["output"]["facts"] = facts
    counts = []

    def capture(conn, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith("SELECT"):
            counts.append(statement)

    sa.event.listen(conn, "before_cursor_execute", capture)
    try:
        aid = context["activity_id"]
        activity_note(conn, aid, now=FIXED_NOW, for_display=True)
        before = len(counts)
        apply_activity(conn, aid, [row], FIXED_NOW)
        counts.clear()
        note = activity_note(conn, aid, now=FIXED_NOW, for_display=True)
        assert len(counts) == before
        assert len(note["display"]["methods"][context["method_id"]]["tables"]) == 1
        app = create_app(Settings(_env_file=None, maple_py_database_url=None))
        app.dependency_overrides[search_connection] = lambda: conn
        with TestClient(app) as client:
            data = client.get("/api/activities/" + aid).json()
            method = next(v for v in data["methods"] if v["id"] == context["method_id"])
            assert [f["text"] for f in method["facts"]] == [f["text"] for f in facts]
            page = client.get("/activities/" + aid).text
            assert "見下方官方表格" not in page
            assert 'class="summary-table"' in page
    finally:
        sa.event.remove(conn, "before_cursor_execute", capture)
