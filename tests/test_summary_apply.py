"""Summary writes are atomic, citation-complete and independent of official data."""

import json
from contextlib import contextmanager
from copy import deepcopy
from types import SimpleNamespace
from uuid import uuid4

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from test_player_qa import FakeChat, generator

from app import models as m
from app import summary_apply as apply
from app.config import ROOT
from app.corrections import append_version
from app.discovery import prepare_notice
from app.node_backup.html import fingerprint
from app.notice_rules import pin_rules
from app.periods import FIXED_NOW
from app.row_writer import write_rows
from app.summary_content import PROMPT, summarize_method
from app.summary_generate import SummaryRun, run_identity
from app.summary_sources import load_contexts
from app.summary_store import current_summary

URL = "https://maplestory-event.beanfun.com/Event/E99991111/Index"
HTML = (
    '<div class="content"><h1>Summary</h1><div><h3>活動時間：</h3>'
    "<p>2026/01/01 ~ 2026/12/31</p></div><div><h3>Summary</h3>"
    "<h2>Alpha</h2><p>活動日期：2026/01/01 ~ 2026/12/31</p>"
    "<p>活動資格：每個帳號</p><p>完成任務可領取測試幣十枚</p>"
    "<h3>Beta</h3><p>每週領取一次</p>"
    "<hr><h2>Gamma</h2><p>活動日期：2026/01/01 ~ 2026/12/31</p>"
    '<p>活動資格：所有角色</p><img src="https://tw.hicdn.beanfun.com/test.png">'
    "</div></div>"
)
OWNED = {"processing_runs", "facts", "method_summaries", "fact_sources"}


def reimport(conn, html):
    rows, _ = prepare_notice(
        URL, {"title": "Summary", "html": html}, FIXED_NOW, rule_version="v2"
    )
    write_rows(conn, rows)


@pytest.fixture
def summary_db(test_database):
    with test_database.engine.connect() as conn:
        transaction = conn.begin()
        try:
            schema = "py_test_" + uuid4().hex
            conn.execute(sa.schema.CreateSchema(schema))
            config = Config(str(ROOT / "alembic.ini"))
            config.attributes.update(connection=conn, version_table_schema=schema)
            command.upgrade(config, "head")
            nid = fingerprint(URL)[:24]
            conn.execute(
                m.notices.insert().values(
                    id=nid, url=URL, title="Summary", kind="version"
                )
            )
            pin_rules(conn, [nid], "v2")
            reimport(conn, HTML)
            yield conn, nid, config, schema
        finally:
            transaction.rollback()


def records(conn, nid):
    contexts = load_contexts(conn, [nid])
    result = []
    for c in contexts:
        blocks = [b for b in c["blocks"] if b["text"]]
        value = {
            "facts": [
                {
                    "kind": "reward",
                    "text": "測試幣",
                    "block_ids": [b["id"] for b in blocks[:2]],
                }
            ],
            "missing_information": "",
        }
        model = FakeChat(outputs=[value], calls=[])
        row = summarize_method(generator(model), c)
        result.append(
            {
                **row,
                **{
                    k: c[k]
                    for k in ("notice_id", "activity_id", "rule_version", "split_hash")
                },
                "terminal": True,
            }
        )
    return contexts, result


def groups(rows):
    result = {}
    for row in rows:
        result.setdefault(row["activity_id"], []).append(row)
    return result


def counts(conn):
    return {
        name: conn.scalar(
            sa.select(sa.func.count()).select_from(m.metadata.tables[name])
        )
        for name in OWNED
    }


def protected(conn):
    return {
        name: [
            dict(r)
            for r in conn.execute(
                sa.select(t).order_by(*t.primary_key.columns)
            ).mappings()
        ]
        for name, t in m.metadata.tables.items()
        if name not in OWNED
    }


def test_dry_run_atomic_apply_all_citations_and_personal_data_unchanged(summary_db):
    from app.watch import current_targets

    conn, nid, *_ = summary_db
    contexts, rows = records(conn, nid)
    c = contexts[0]
    conn.execute(
        m.watches.insert().values(
            id=c["activity_id"],
            kind="activity",
            label="Saved",
            version="official",
            seen_version="official",
        )
    )
    append_version(
        conn,
        c["activity_id"],
        c["method_id"],
        "rewards",
        "save",
        "Personal reward",
        {},
        "Alpha",
    )
    before = protected(conn)
    targets_before = current_targets(conn)
    for aid, selected in groups(rows).items():
        assert all(p["eligible"] for p in apply.plan_activity(conn, aid, selected))
    assert not any(counts(conn).values())
    for aid, selected in groups(rows).items():
        assert all(
            p["applied"] for p in apply.apply_activity(conn, aid, selected, FIXED_NOW)
        )
    assert protected(conn) == before
    assert current_targets(conn) == targets_before
    generated = [r for r in rows if r["status"] == "generated"]
    assert counts(conn)["facts"] == len(generated)
    assert counts(conn)["fact_sources"] == 2 * len(generated)
    for context in load_contexts(conn, [nid]):
        summary = current_summary(conn, context)
        assert context["has_summary"] and summary
        for fact in summary["facts"]:
            assert len(fact["source_ids"]) == 2
            assert fact["source_id"] == fact["source_ids"][0]
    after = counts(conn)
    for aid, selected in groups(rows).items():
        assert all(
            p["skip_reason"] == "already_has_summary"
            for p in apply.apply_activity(conn, aid, selected, FIXED_NOW)
        )
    assert counts(conn) == after


def test_source_update_preserves_only_unchanged_inputs_and_keeps_history(summary_db):
    conn, nid, *_ = summary_db
    contexts, rows = records(conn, nid)
    for aid, selected in groups(rows).items():
        apply.apply_activity(conn, aid, selected, FIXED_NOW)
    before = counts(conn)
    old = {c["method_name"]: current_summary(conn, c) for c in contexts}
    reimport(
        conn,
        HTML.replace(
            "<h2>Alpha</h2>", "<h2>Alpha</h2><p>如有任何問題，請聯絡客服中心。</p>"
        ),
    )
    for context in load_contexts(conn, [nid]):
        summary = current_summary(conn, context)
        assert summary and summary["id"] == old[context["method_name"]]["id"]
        assert context["has_summary"]
        allowed = {b["id"] for b in context["blocks"]}
        assert all(set(f["source_ids"]) <= allowed for f in summary["facts"])
    reimport(conn, HTML.replace("測試幣十枚", "測試幣十一枚"))
    now = {c["method_name"]: c for c in load_contexts(conn, [nid])}
    assert current_summary(conn, now["Alpha"]) is None
    assert not now["Alpha"]["has_summary"]
    assert current_summary(conn, now["Beta"])
    assert counts(conn) == before
    for aid, selected in groups(rows).items():
        plans = apply.plan_activity(conn, aid, selected)
        if any(p["method_id"] == now["Alpha"]["method_id"] for p in plans):
            assert (
                next(p for p in plans if p["method_id"] == now["Alpha"]["method_id"])[
                    "skip_reason"
                ]
                == "source_changed"
            )


def test_activity_failure_rolls_back_every_method_and_other_activity_can_continue(
    summary_db, monkeypatch
):
    conn, nid, *_ = summary_db
    _, rows = records(conn, nid)
    selected = next(r for r in groups(rows).values() if len(r) == 2)
    original = apply.insert_summary
    called = []

    def fail(connection, *args):
        value = original(connection, *args)
        called.append(value)
        if len(called) == 2:
            raise RuntimeError("injected failure after insertion")
        return value

    monkeypatch.setattr(apply, "insert_summary", fail)
    with pytest.raises(RuntimeError):
        apply.apply_activity(conn, selected[0]["activity_id"], selected, FIXED_NOW)
    assert not any(counts(conn).values())
    monkeypatch.setattr(apply, "insert_summary", original)
    other = next(r for r in groups(rows).values() if len(r) == 1)
    apply.apply_activity(conn, other[0]["activity_id"], other, FIXED_NOW)
    assert counts(conn)["method_summaries"] == 1


def test_lock_rechecks_source_and_split_and_rejects_tampered_input(
    summary_db, monkeypatch
):
    conn, nid, *_ = summary_db
    _, rows = records(conn, nid)
    selected = next(r for r in groups(rows).values() if len(r) == 2)
    original = apply.write_lock

    def locked(connection):
        original(connection)
        reimport(connection, HTML.replace("測試幣十枚", "測試幣十一枚"))

    monkeypatch.setattr(apply, "write_lock", locked)
    plans = apply.apply_activity(conn, selected[0]["activity_id"], selected, FIXED_NOW)
    assert any(p["skip_reason"] == "source_changed" for p in plans)
    assert counts(conn)["method_summaries"] == 1
    monkeypatch.setattr(apply, "write_lock", original)
    fresh, fresh_rows = records(conn, nid)
    changed = deepcopy(fresh_rows[0])
    changed["split_hash"] = "changed"
    assert (
        apply.plan_activity(conn, changed["activity_id"], [changed])[0]["skip_reason"]
        == "split_changed"
    )
    changed["input"]["blocks"][0]["text"] = "tampered"
    with pytest.raises(ValueError, match="hash is invalid"):
        apply.plan_activity(conn, changed["activity_id"], [changed])


def test_migration_downgrades_when_empty_but_preserves_populated_history(summary_db):
    conn, nid, config, schema = summary_db
    command.downgrade(config, "0015_notice_rule_upgrades")
    assert "method_summaries" not in sa.inspect(conn).get_table_names(schema=schema)
    contexts, rows = records(conn, nid)
    assert contexts and all(
        p["eligible"]
        for aid, selected in groups(rows).items()
        for p in apply.plan_activity(conn, aid, selected)
    )
    command.upgrade(config, "head")
    for aid, selected in groups(rows).items():
        apply.apply_activity(conn, aid, selected, FIXED_NOW)
    with pytest.raises(ValueError, match="history exists"):
        command.downgrade(config, "0015_notice_rule_upgrades")


def test_default_cli_is_readonly_and_validates_artifacts(
    summary_db, tmp_path, monkeypatch
):
    conn, nid, *_ = summary_db
    contexts = load_contexts(conn, [nid])
    source = tmp_path / "results"
    run = SummaryRun(
        source,
        run_identity(contexts, [["fake", "fake-0"]], 0),
        prompt_reason="Synthetic stage3 integration",
    )
    model = FakeChat(
        outputs=[
            {
                "facts": [
                    {
                        "kind": "reward",
                        "text": "Test",
                        "block_ids": [c["blocks"][0]["id"]],
                    }
                ],
                "missing_information": "",
            }
            for c in contexts
        ],
        calls=[],
    )
    run.generate(contexts, generator(model))
    modes = []

    @contextmanager
    def begin():
        yield conn

    original = conn.exec_driver_sql

    def sql(statement, *args, **kwargs):
        if statement == "SET TRANSACTION READ ONLY":
            modes.append(statement)
            return None
        return original(statement, *args, **kwargs)

    monkeypatch.setattr(conn, "exec_driver_sql", sql)
    monkeypatch.setattr(
        apply,
        "Settings",
        lambda: SimpleNamespace(
            maple_test_database_url="postgresql://unused/maple_test"
        ),
    )
    monkeypatch.setattr(
        apply,
        "create_database",
        lambda _: SimpleNamespace(
            engine=SimpleNamespace(begin=begin), close=lambda: None
        ),
    )
    output = tmp_path / "apply.jsonl"
    args = [
        "--database",
        "maple_test",
        "--notice-id",
        nid,
        "--input",
        str(source),
        "--output",
        str(output),
    ]
    apply.main(args)
    assert modes and not any(counts(conn).values())
    apply.main(args + ["--apply"])
    assert counts(conn)["method_summaries"] == len(contexts)
    events = [
        json.loads(line) for line in output.read_text(encoding="utf-8").splitlines()
    ]
    assert all(e["mode"] == "dry-run" for e in events[: len(groups(run.rows))])
    (source / "prompt.txt").write_text(PROMPT + "changed", encoding="utf-8")
    with pytest.raises(ValueError, match="differs from frozen"):
        apply.load_results(source, [nid])


def test_invalid_citation_fact_is_rejected_and_valid_multi_citation_survives(
    summary_db,
):
    from app.summary_content import SummaryOutput, validate_output

    conn, nid, *_ = summary_db
    _, rows = records(conn, nid)
    row = next(r for r in rows if r["status"] == "generated")
    row["output"]["facts"].append(
        {
            "kind": "limits",
            "text": "Invalid",
            "block_ids": [row["facts"][0]["block_ids"][0], "invented"],
        }
    )
    row.update(
        validate_output(
            SummaryOutput.model_validate(row["output"]), row["input"]["blocks"]
        )
    )
    result = apply.apply_activity(conn, row["activity_id"], [row], FIXED_NOW)[0]
    assert result["applied"] and result["rejected_facts"] == 1
    assert counts(conn)["facts"] == 1 and counts(conn)["fact_sources"] == 2
    fact = conn.execute(sa.select(m.fact_sources)).mappings().first()
    with pytest.raises(sa.exc.IntegrityError), conn.begin_nested():
        conn.execute(
            m.fact_sources.insert().values(
                **{**dict(fact), "source_id": "invented", "position": 10}
            )
        )
    with pytest.raises(ValueError, match="personal data"):
        write_rows(conn, {"method_summaries": {("bad",): {"id": "bad"}}})


def test_manual_summary_warning_retained_without_copying_facts_to_source_projection(
    summary_db,
):
    from app.manual_splits import split_view
    from app.split_projection import current_rows, preserve_method_data

    conn, nid, *_ = summary_db
    _, rows = records(conn, nid)
    for aid, selected in groups(rows).items():
        apply.apply_activity(conn, aid, selected, FIXED_NOW)
    reimport(conn, HTML + "<!-- unrelated snapshot change -->")
    view = split_view(conn, nid)
    assert any(
        "需要重新產生並套用摘要" in editor["summary_warning"]
        for editor in view["editor_data"]
    )
    proposed, _ = prepare_notice(
        URL, {"title": "Summary", "html": HTML}, FIXED_NOW, rule_version="v2"
    )
    preserve_method_data(conn, proposed, current_rows(conn, nid))
    assert not proposed["facts"]
    assert counts(conn)["facts"] > 0
