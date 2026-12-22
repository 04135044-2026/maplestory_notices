"""Formal review regressions for scoped CLI runs and stable summary display."""

import json
from contextlib import contextmanager
from datetime import timedelta
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from alembic import command
from test_note_display import fact, note_with, render, source
from test_player_qa import FakeChat
from test_summary_apply import HTML, counts, groups, records, reimport
from test_summary_apply import summary_db as summary_db
from test_summary_generate import inputs, output

from app import models as m
from app import summary_apply as apply
from app import summary_store as store
from app.manual_splits import split_view
from app.notes import activity_note
from app.periods import FIXED_NOW
from app.summary_generate import SummaryRun, run_identity
from app.summary_generate import main as generate_main
from app.summary_sources import load_contexts, select_methods


def test_generate_cli_selects_repeated_methods_and_identity(tmp_path, monkeypatch):
    from app import config, db, model_call_import, qa_models, summary_sources

    contexts = inputs(3)
    model = FakeChat(outputs=[output(), output()], calls=[])
    modes = []
    imports = []

    def import_generated(directory, purpose):
        assert (directory / "methods.jsonl").exists()
        imports.append((directory, purpose))

    # auto_import binds its own Settings/create_database aliases at import time.
    # This CLI scope test must not fall through to that separate persistence path.
    monkeypatch.setattr(model_call_import, "auto_import", import_generated)

    @contextmanager
    def begin():
        yield SimpleNamespace(exec_driver_sql=modes.append)

    monkeypatch.setattr(
        config,
        "Settings",
        lambda: SimpleNamespace(maple_py_database_url="postgresql://unused/maple_py"),
    )
    monkeypatch.setattr(
        db,
        "create_database",
        lambda _: SimpleNamespace(
            engine=SimpleNamespace(begin=begin), close=lambda: None
        ),
    )
    monkeypatch.setattr(summary_sources, "load_contexts", lambda c, n: contexts)
    monkeypatch.setattr(
        qa_models, "configured_models", lambda _: ([("fake", "fake-0", model)], 0)
    )
    path = tmp_path / "chosen"
    args = [
        "--notice-id",
        "n",
        "--method-id",
        "m0",
        "--method-id",
        "m2",
        "--output",
        str(path),
        "--execute",
        "--prompt-reason",
        "Synthetic review test",
    ]
    generate_main(args)
    assert len(model.calls) == 2
    identity = json.loads((path / "identity.json").read_text(encoding="utf-8"))
    assert [r["method_id"] for r in identity["inputs"]] == ["m0", "m2"]
    generate_main(args + ["--resume"])
    assert len(model.calls) == 2
    assert modes == ["SET TRANSACTION READ ONLY"] * 2
    with pytest.raises(ValueError, match="not current methods"):
        generate_main(
            [
                "--notice-id",
                "n",
                "--method-id",
                "foreign",
                "--output",
                str(tmp_path / "invalid"),
                "--execute",
            ]
        )
    assert not (tmp_path / "invalid").exists()
    assert len(model.calls) == 2
    assert imports == [(path, "摘要產生")] * 2


@pytest.mark.parametrize("include,exclude", [(["missing"], []), ([], ["foreign"])])
def test_method_scope_rejects_unknown_and_foreign_ids(include, exclude):
    with pytest.raises(ValueError, match="not current methods"):
        select_methods(inputs(2), include, exclude)


def cli_artifacts(conn, nid, path, monkeypatch):
    contexts = load_contexts(conn, [nid])
    run = SummaryRun(
        path,
        run_identity(contexts, [["fake", "fake-0"]], 0),
        prompt_reason="Synthetic review fixture",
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
    from test_player_qa import generator

    run.generate(contexts, generator(model))

    @contextmanager
    def begin():
        yield conn

    original = conn.exec_driver_sql
    monkeypatch.setattr(
        conn,
        "exec_driver_sql",
        lambda sql, *a, **k: (
            None if sql == "SET TRANSACTION READ ONLY" else original(sql, *a, **k)
        ),
    )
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
    return contexts, [
        "--database",
        "maple_test",
        "--notice-id",
        nid,
        "--input",
        str(path),
    ]


@pytest.mark.database
def test_apply_includes_excludes_reports_and_keeps_other_methods_untouched(
    summary_db, tmp_path, monkeypatch
):
    conn, nid, *_ = summary_db
    contexts, args = cli_artifacts(conn, nid, tmp_path / "results", monkeypatch)
    chosen = [c for c in contexts if c["method_name"] in {"Alpha", "Beta"}]
    kept, excluded = chosen
    output_path = tmp_path / "applied.jsonl"
    args += [
        "--output",
        str(output_path),
        "--method-id",
        kept["method_id"],
        "--method-id",
        excluded["method_id"],
        "--exclude-method-id",
        excluded["method_id"],
    ]
    apply.main(args)
    assert not any(counts(conn).values())
    apply.main(args + ["--apply"])
    assert counts(conn)["method_summaries"] == 1
    assert conn.scalar(sa.select(m.method_summaries.c.method_id)) == kept["method_id"]
    events = [
        json.loads(line)
        for line in output_path.read_text(encoding="utf-8").splitlines()
    ]
    for mode in ("dry-run", "apply"):
        selection = next(
            e for e in events if e["mode"] == mode and "excluded_methods" in e
        )
        assert selection["excluded_methods"] == [
            {
                "method_id": excluded["method_id"],
                "activity_id": excluded["activity_id"],
                "skip_reason": "excluded_by_request",
            }
        ]


@pytest.mark.database
@pytest.mark.parametrize("option", ["--method-id", "--exclude-method-id"])
def test_apply_cli_invalid_method_never_writes(
    summary_db, tmp_path, monkeypatch, option
):
    conn, nid, *_ = summary_db
    _, args = cli_artifacts(conn, nid, tmp_path / "results", monkeypatch)
    output_path = tmp_path / "invalid.jsonl"
    with pytest.raises(ValueError, match="not current methods"):
        apply.main(
            args + ["--output", str(output_path), option, "outside-notice", "--apply"]
        )
    assert not any(counts(conn).values())
    assert not output_path.exists()


@pytest.mark.database
@pytest.mark.parametrize("invalid_only", [False, True])
def test_generated_with_no_valid_facts_cannot_be_applied(summary_db, invalid_only):
    conn, nid, *_ = summary_db
    contexts, rows = records(conn, nid)
    row = next(r for r in rows if r["status"] == "generated")
    row["facts"] = []
    row["output"]["facts"] = (
        [{"kind": "reward", "text": "Unsupported", "block_ids": ["invalid"]}]
        if invalid_only
        else []
    )
    plans = apply.apply_activity(conn, row["activity_id"], [row], FIXED_NOW)
    assert plans[0]["skip_reason"] == "no_valid_facts"
    assert not plans[0]["eligible"] and not plans[0]["applied"]
    assert not any(counts(conn).values())
    assert not next(
        c for c in load_contexts(conn, [nid]) if c["method_id"] == row["method_id"]
    )["has_summary"]


@pytest.mark.database
def test_prompt_changes_keep_tables_no_text_and_exclude_expired_facts(
    summary_db, monkeypatch
):
    conn, nid, *_ = summary_db
    table = (
        "<table><tr><th>獎勵</th></tr>"
        + "".join(f"<tr><td>獎勵{i}</td></tr>" for i in range(10))
        + "</table>"
    )
    reimport(conn, HTML.replace("測試幣十枚</p>", "測試幣十枚</p>" + table))
    contexts, rows = records(conn, nid)
    alpha = next(c for c in contexts if c["method_name"] == "Alpha")
    tid = next(b["id"] for b in alpha["blocks"] if b["kind"] == "table")
    row = next(r for r in rows if r["method_id"] == alpha["method_id"])
    row["facts"] = [
        {"kind": "reward", "text": f"獎勵{i}", "block_ids": [tid]} for i in range(6)
    ]
    row["output"]["facts"] = row["facts"]
    beta = next(c for c in contexts if c["method_name"] == "Beta")
    beta_row = next(r for r in rows if r["method_id"] == beta["method_id"])
    for aid, selected in groups([r for r in rows if r != beta_row]).items():
        apply.apply_activity(conn, aid, selected, FIXED_NOW)
    validated, _ = store.validate_record(beta_row, beta)
    store.insert_summary(
        conn, beta, {**beta_row, "input_hash": "stale-input"}, validated, FIXED_NOW
    )
    monkeypatch.setattr(store, "PROMPT_FROZEN_SHA256", "future-prompt")
    note = activity_note(conn, alpha["activity_id"], now=FIXED_NOW, for_display=True)
    method = next(v for v in note["methods"] if v["id"] == alpha["method_id"])
    assert method["org_summary"] and all(f["label"] == "獎勵" for f in method["facts"])
    assert len(note["display"]["methods"][alpha["method_id"]]["tables"]) == 1
    beta_method = next(v for v in note["methods"] if v["id"] == beta["method_id"])
    assert beta_method["summary_pending"] and not beta_method["facts"]
    current = {c["method_name"]: c for c in load_contexts(conn, [nid])}
    assert not current["Beta"]["has_summary"]
    gamma = next(c for c in contexts if c["method_name"] == "Gamma")
    gamma_note = activity_note(
        conn, gamma["activity_id"], now=FIXED_NOW, for_display=True
    )
    assert (
        next(v for v in gamma_note["methods"] if v["id"] == gamma["method_id"])[
            "summary_status"
        ]
        == "no_text"
    )
    # The newest input-compatible summary wins even when its prompt is older.
    validated, _ = store.validate_record(row, alpha)
    store.insert_summary(
        conn,
        alpha,
        row,
        {**validated, "facts": [{**row["facts"][0], "text": "Newer reward"}]},
        FIXED_NOW + timedelta(seconds=1),
    )
    assert store.current_summary(conn, alpha)["facts"][0]["text"] == "Newer reward"
    reimport(
        conn,
        HTML.replace("測試幣十枚", "測試幣十一枚").replace(
            "測試幣十一枚</p>", "測試幣十一枚</p>" + table
        ),
    )
    note = activity_note(conn, alpha["activity_id"], now=FIXED_NOW, for_display=True)
    assert next(v for v in note["methods"] if v["id"] == alpha["method_id"])[
        "summary_pending"
    ]


def test_official_eligibility_and_own_condition_are_distinct_and_deduplicated():
    sources = [
        {**source("own"), "text": "參加條件：菁英設計師"},
        {**source("shared"), "text": "活動資格：Lv200，以帳號為單位進行"},
    ]
    note = note_with(
        [
            fact("duplicate1", "參加資格", "菁英設計師", kind="eligibility"),
            fact(
                "duplicate2", "參加資格", "Lv200，以帳號為單位進行", kind="eligibility"
            ),
        ],
        rule_sources=sources,
        own_source_ids=["own"],
    )
    page = render(note)
    assert page.get_text().count("參加條件：菁英設計師") == 1
    assert page.get_text().count("活動資格：Lv200，以帳號為單位進行") == 1
    assert not page.select("[data-fact-id]")
    sources.append({**source("own-eligibility"), "text": "活動資格：特殊角色"})
    note["methods"][0]["own_source_ids"].append("own-eligibility")
    # Shared qualifications now appear in the page header, outside the method.
    text = render(note).get_text()
    assert "活動資格：特殊角色" in text
    # The extra model fact remains because it no longer duplicates the own rule.
    assert "參加條件：菁英設計師" in text


@pytest.mark.database
@pytest.mark.parametrize("migrated", [False, True])
def test_split_select_count_is_constant_with_more_methods(
    summary_db, migrated, record_property
):
    conn, nid, config, _ = summary_db
    if migrated:
        _, rows = records(conn, nid)
        for aid, selected in groups(rows).items():
            apply.apply_activity(conn, aid, selected, FIXED_NOW)
    else:
        command.downgrade(config, "0015_notice_rule_upgrades")
    queries = []

    def capture(conn, cursor, statement, parameters, context, executemany):
        queries.append(statement)

    sa.event.listen(conn, "before_cursor_execute", capture)
    try:
        view = split_view(conn, nid)
        small = len(queries)
        record_property("select_count", small)
        assert all(s.lstrip().upper().startswith("SELECT") for s in queries)
        if migrated:
            assert any(
                "條摘要" in child["summary_warning"] for child in view["editor_data"]
            )
        extra = "".join(f"<h3>Extra{i}</h3><p>取得獎勵{i}</p>" for i in range(20))
        reimport(conn, HTML.replace("<h3>Beta</h3>", extra + "<h3>Beta</h3>"))
        queries.clear()
        split_view(conn, nid)
        assert len(queries) == small
    finally:
        sa.event.remove(conn, "before_cursor_execute", capture)


@pytest.mark.database
def test_apply_exclude_only_reports_stale_methods_without_silently_dropping_them(
    summary_db, tmp_path, monkeypatch
):
    conn, nid, *_ = summary_db
    contexts, args = cli_artifacts(conn, nid, tmp_path / "results", monkeypatch)
    removed = next(c for c in contexts if c["method_name"] == "Beta")
    excluded = next(c for c in contexts if c["method_name"] == "Gamma")
    reimport(conn, HTML.replace("<h3>Beta</h3><p>每週領取一次</p>", ""))
    output_path = tmp_path / "excluded.jsonl"
    apply.main(
        args
        + ["--output", str(output_path), "--exclude-method-id", excluded["method_id"]]
    )
    events = [
        json.loads(line)
        for line in output_path.read_text(encoding="utf-8").splitlines()
    ]
    plan = next(
        p
        for e in events
        for p in e.get("methods", [])
        if p["method_id"] == removed["method_id"]
    )
    assert plan["skip_reason"] == "not_current_method"
    assert all(
        p["method_id"] != excluded["method_id"]
        for e in events
        for p in e.get("methods", [])
    )
    assert events[0]["excluded_methods"][0]["method_id"] == excluded["method_id"]
    assert not any(counts(conn).values())
