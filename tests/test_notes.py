import hashlib
import json
from collections import Counter

import pytest
import sqlalchemy as sa
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient
from test_node_import import frozen_backup as frozen_backup
from test_node_import import imported as imported
from test_node_import import imported_store as imported_store

from app import models as m
from app.config import ROOT
from app.main import create_app, search_connection
from app.notes import activity_note
from app.periods import FIXED_NOW

GOLDEN = json.loads(
    (ROOT / "tests/fixtures/node_activity_notes.json").read_text(encoding="utf-8")
)
EXCEPTIONS = json.loads(
    (ROOT / "tests/fixtures/node_activity_note_exceptions.json").read_text(
        encoding="utf-8"
    )
)
PREFIX_FIXES = json.loads(
    (ROOT / "tests/fixtures/period_prefix_display_fixes.json").read_text(
        encoding="utf-8"
    )
)["changes"]


def hashed(text):
    return hashlib.sha256(text.encode()).hexdigest()


def periods(values, scope=None):
    rows = []
    for p in values:
        value_hash = hashed(p["text"])
        fix = next(
            (
                f
                for f in PREFIX_FIXES
                if scope == (f["activity_id"], f["method_id"])
                and p["kind"] == f["kind"]
            ),
            None,
        )
        if fix:
            assert value_hash == fix["new_hash"]
            value_hash = fix["old_hash"]
        rows.append({"label": p["label"], "text_hash": value_hash})
    return rows


@pytest.mark.database
def test_all_notes_against_actual_node_player_renderer(imported, record_property):
    connection, _, report = imported
    versions = {
        v["activity_id"]: v
        for v in connection.execute(sa.select(m.activity_versions)).mappings()
    }
    source_ids = {
        (r["activity_version_id"], r["source_id"]): r["original_id"]
        for r in connection.execute(
            sa.select(
                m.activity_blocks.c.activity_version_id,
                m.activity_blocks.c.source_id,
                m.original_blocks.c.source_id.label("original_id"),
            ).join(
                m.original_blocks,
                m.original_blocks.c.id == m.activity_blocks.c.block_id,
            )
        ).mappings()
    }
    differences = []
    changed78 = set()
    stats = Counter()
    for expected in GOLDEN["entries"]:
        actual = activity_note(
            connection,
            expected["id"],
            now=FIXED_NOW,
            for_display=True,
            supplement_notice=False,
        )
        stats["empty_headers_hidden"] += not actual["display"]["summary_rows"]
        assert hashed(actual["title"]) == expected["title_hash"]
        assert hashed(actual["official_url"]) == expected["official_url_hash"]
        expected78 = {
            "《夢幻共演Ten》中獎名單公佈": "進行中",
            "派對樂園": "時間待確認",
        }.get(actual["title"])
        assert actual["state"] == (expected78 or expected["state"])
        if expected78:
            changed78.update([actual["id"], *(v["id"] for v in actual["methods"])])
            assert all(v["state"] == expected78 for v in actual["methods"])
        if periods(actual["periods"], (actual["id"], None)) != expected["periods"]:
            differences.append(
                [
                    actual["id"],
                    "activity-periods",
                    periods(actual["periods"], (actual["id"], None)),
                    expected["periods"],
                ]
            )
        eligibility = actual["eligibility"]
        e = [
            {
                "label": "參加資格",
                "text_hash": hashed(
                    eligibility["text"] if eligibility else "未載明／待確認"
                ),
                "source_id": None,
            }
        ]
        shared = actual["shared_eligibility"]
        if shared and (not eligibility or shared["text"] != eligibility["text"]):
            e.append(
                {
                    "label": "參加資格",
                    "text_hash": hashed("版本共用資格 · " + shared["text"]),
                    "source_id": None,
                }
            )
        # Node omits inline IDs for prose eligibility; compare its displayed text.
        if [x["text_hash"] for x in e] != [
            x["text_hash"] for x in expected["eligibility"]
        ]:
            differences.append(
                [actual["id"], "eligibility", e, expected["eligibility"]]
            )
        assert [m["id"] for m in actual["methods"]] == [
            m["id"] for m in expected["methods"]
        ]
        for method, node in zip(actual["methods"], expected["methods"], strict=True):
            facts = [
                {
                    "label": f["label"],
                    "text_hash": hashed(f["text"]),
                    "source_id": f["evidence"]["source_id"],
                }
                for f in method["facts"]
            ]
            if facts != node["facts"]:
                differences.append([method["id"], "facts", facts, node["facts"]])
            view = actual["display"]["methods"][method["id"]]
            stats["facts"] += len(method["facts"])
            stats["fact_headings"] += len(view["groups"])
            stats["period_duplicates"] += len(view["duplicates"])
            stats["missing_facts"] += len(view["missing"])
            stats["missing_sections"] += bool(view["missing"])
            stats["method_states_hidden"] += not view["show_state"]
            represented = (
                [f for g in view["groups"] for f in g["facts"]]
                + view["missing"]
                + view["duplicates"]
            )

            def identity(f):
                return (f["label"], hashed(f["text"]), f["evidence"]["source_id"])

            assert Counter(map(identity, represented)) == Counter(
                map(identity, method["facts"])
            )
            for group in view["groups"]:
                assert group["facts"] == [
                    f
                    for f in method["facts"]
                    if f["label"] == group["label"] and f not in view["duplicates"]
                ]
            assert view["missing"] == [
                f for f in method["facts"] if f["label"] == "待確認"
            ]
            for fact in view["duplicates"]:
                version = versions[actual["id"]]
                assert any(
                    fact["label"].strip() == p["label"].strip()
                    and fact["text"].strip() in p["text"]
                    and source_ids.get(
                        (
                            version["id"],
                            version["note_context"]["period_sources"][scope][p["kind"]],
                        )
                    )
                    == fact["evidence"]["source_id"]
                    for scope, values in (
                        ("activity", actual["periods"]),
                        (method["id"], method["periods"]),
                    )
                    for p in values
                )
                assert fact["evidence"]["source_id"] in {
                    s["source_id"] for s in view["originals"]
                }
            if (
                periods(method["periods"], (actual["id"], method["id"]))
                != node["periods"]
            ):
                differences.append(
                    [
                        method["id"],
                        "periods",
                        periods(method["periods"], (actual["id"], method["id"])),
                        node["periods"],
                    ]
                )
            if method["state"] != node["state"]:
                differences.append(
                    [method["id"], "state", method["state"], node["state"]]
                )

    def baseline(d):
        return not (
            d[0] in changed78 and d[1] in ("activity-periods", "periods", "state")
        )

    assert list(filter(baseline, differences)) == [
        e["difference"] for e in EXCEPTIONS if baseline(e["difference"])
    ]
    assert len(GOLDEN["entries"]) == 75
    assert sum(len(e["methods"]) for e in GOLDEN["entries"]) == 207
    assert sum(len(m["facts"]) for e in GOLDEN["entries"] for m in e["methods"]) == 859
    assert connection.scalar(sa.select(sa.func.count()).select_from(m.facts)) == 841
    assert len(report["rejected_facts"]) == 23
    assert GOLDEN["corrections"] == 0
    record_property("ui_stats", json.dumps(stats))


@pytest.mark.database
def test_note_routes_are_read_only_and_share_data(
    imported, settings, monkeypatch, record_property
):
    connection, *_ = imported
    app = create_app(settings, clock=lambda: FIXED_NOW)
    app.dependency_overrides[search_connection] = lambda: connection
    from app import corrections as correction_module
    from app.node_backup.backup import Backup

    def forbidden(*args, **kwargs):
        pytest.fail("A note must not read a backup or write corrections")

    monkeypatch.setattr(Backup, "read", forbidden)
    monkeypatch.setattr(correction_module, "append_version", forbidden)
    aid = GOLDEN["entries"][0]["id"]
    statements = []
    duplicate_dt_count = 0

    def capture(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    sa.event.listen(connection, "before_cursor_execute", capture)
    try:
        with TestClient(app) as client:
            data = client.get("/api/activities/" + aid).json()
            count = len(statements)
            page = client.get("/activities/" + aid)
            assert len(statements) == count * 2 + 8
            assert count == 10 and all(
                s.lstrip().upper().startswith("SELECT") for s in statements
            )
            assert page.status_code == 200
            assert client.get("/api/activities/" + aid).json() == data
            soup = BeautifulSoup(page.text, "html.parser")
            assert soup.h1.text == data["title"]
            assert soup.select_one('nav a[href="/"]')
            assert soup.select_one(".official-button")["href"] == data["official_url"]
            assert [a["id"] for a in soup.select("article.note-method")] == [
                m["id"] for m in data["methods"]
            ]
            assert "#:~:text=" in page.text
            assert not soup.select(
                "form:not([action='/watch']):not([action='/qa']), "
                "script:not([src='/note-images.js']):not([src='/partial.js']):not([src='/admin.js'])"
            )
            assert soup.select_one("form[action='/qa'] textarea")["maxlength"] == "300"
            assert soup.select_one("form[action='/watch'] button").text == "關注活動"
            assert soup.select_one("script[src='/note-images.js']").has_attr("defer")
            assert not soup.select('a[href*="issues"], a[href*="ask"]')
            assert all(
                not d.has_attr("open") for d in soup.select("details:not(.qa-activity)")
            )
            assert soup.select_one("details.qa-activity[open]")
            assert "核對原文" not in page.text
            assert "display" not in data
            assert client.get("/activities/missing").status_code == 404
            missing = client.get("/activities/missing")
            assert (
                "找不到這個活動" in missing.text
                and "text/html" in missing.headers["content-type"]
            )
            assert client.get("/api/activities/missing").json() == {
                "detail": "找不到這個活動"
            }
            long = client.get("/", params={"q": "字" * 501})
            assert (
                long.status_code == 422 and "text/html" in long.headers["content-type"]
            )
            assert "搜尋文字不可超過 500 字" in long.text
            for entry in GOLDEN["entries"]:
                display = activity_note(
                    connection, entry["id"], now=FIXED_NOW, for_display=True
                )["display"]
                statements.clear()
                note = client.get("/api/activities/" + entry["id"]).json()
                assert len(statements) == 10
                assert all(s.lstrip().upper().startswith("SELECT") for s in statements)
                assert bool(note["related_notices"]) == (
                    entry["id"] in GOLDEN["related"]
                )
                page = client.get("/activities/" + entry["id"])
                assert page.status_code == 200 and len(statements) == 28
                html = BeautifulSoup(page.text, "html.parser")
                assert [v["id"] for v in html.select("article.note-method")] == [
                    v["id"] for v in note["methods"]
                ]
                for section, method in zip(
                    html.select("article.note-method"), note["methods"], strict=True
                ):
                    view = display["methods"][method["id"]]
                    labels = [dt.text for dt in section.select("dt")]
                    duplicate_dt_count += len(labels) - len(set(labels))
                    assert len(labels) == len(set(labels))
                    displayed = {
                        f["id"]: f
                        for f in method["facts"]
                        if f not in view["duplicates"]
                    }
                    cells = section.select(".note-fact[data-fact-id]")
                    header_text = html.select_one(".activity-meta").text
                    for fid in set(displayed) - {c["data-fact-id"] for c in cells}:
                        f = displayed[fid]
                        if f["label"] == "參加資格":
                            assert f["text"] in header_text
                        else:
                            assert not f["manual"]
                            sentences = [
                                r
                                for g in view["layout_groups"]
                                for r in g["facts"]
                                if "reward_names" in r
                            ]
                            assert any(
                                e["source_id"] == r["source_id"]
                                for e in f["evidences"]
                                for r in sentences
                            )
                    assert {c["data-fact-id"] for c in cells} <= set(displayed)
                    for cell in cells:
                        expected = displayed[cell["data-fact-id"]]["text"]
                        assert cell.select_one(".fact-text").text == expected
                        assert not cell.select("details")
                    blocks = section.select(
                        "details.method-originals, details.official-originals"
                    )
                    assert len(blocks) == 1 and not blocks[0].has_attr("open")
                    ids = [
                        s["data-source-id"]
                        for s in blocks[0].select("section[data-source-id]")
                    ]
                    assert len(ids) == len(set(ids))
                    if not method["summary_pending"]:
                        assert set(ids) == {
                            f["evidence"]["source_id"] for f in method["facts"]
                        } | {
                            s["source_id"]
                            for s in note["original_images"]
                            if method["id"] in s["method_ids"]
                        }
                    assert (
                        bool(
                            section.select(":scope > .method-organized > .state-badge")
                        )
                        == view["show_state"]
                    )
                    assert (
                        bool(section.select("details.official-originals"))
                        == method["summary_pending"]
                    )
    finally:
        sa.event.remove(connection, "before_cursor_execute", capture)
    record_property("duplicate_dt_count", duplicate_dt_count)


@pytest.mark.database
def test_period_prefix_fixes_preserve_data_and_reach_search_display(
    imported, record_property
):
    from app.periods import database_timelines, period_text
    from app.search import search_catalog
    from app.search_terms import REWARD_TYPES

    connection, *_ = imported
    timelines = database_timelines(connection, require_search=True)
    changed = {}
    for scope, timeline in timelines.items():
        for kind in ("participation", "opening", "claim", "effect"):
            period = timeline[kind]
            raw = (period.get("source") or {}).get("text", "")
            if (
                not any(period.get(k) for k in ("start", "end", "permanent", "phases"))
                and raw
            ):
                before = raw + "（時間待確認）"
                if before != period_text(period):
                    changed[(*scope, kind)] = (
                        hashed(before),
                        hashed(period_text(period)),
                    )
    assert changed == {
        (f["activity_id"], f["method_id"], f["kind"]): (f["old_hash"], f["new_hash"])
        for f in PREFIX_FIXES
    }
    assert len(changed) == 12 and all(mid is not None for _, mid, _ in changed)
    cards = [
        r
        for kind in REWARD_TYPES
        for r in search_catalog(connection, reward_type=kind, now=FIXED_NOW)
    ]
    affected = [
        r
        for r in cards
        if (r["activity_id"], r["method_id"], "participation") in changed
    ]
    for row in affected:
        assert (
            hashed(row["participation_text"])
            == changed[(row["activity_id"], row["method_id"], "participation")][1]
        )
    record_property(
        "prefix_fix_stats",
        json.dumps(
            {
                "timeline_periods": len(changed),
                "note_period_rows": sum(
                    f["rendered_note_period"] for f in PREFIX_FIXES
                ),
                "reward_cards": len(affected),
                "reward_card_methods": len({r["method_id"] for r in affected}),
            }
        ),
    )


@pytest.mark.database
def test_revision_three_replay_adds_note_context_without_duplicates(imported):
    from app.import_node import import_backup

    connection, backup, report = imported
    before = {
        t.name: connection.scalar(sa.select(sa.func.count()).select_from(t))
        for t in m.metadata.sorted_tables
    }
    connection.execute(m.activity_versions.update().values(note_context=sa.null()))
    connection.execute(
        m.import_batches.update().values(report={**report, "import_revision": 3})
    )
    with pytest.raises(ValueError, match="needs reimport"):
        activity_note(connection, GOLDEN["entries"][0]["id"], now=FIXED_NOW)
    replay = import_backup(connection, backup)
    assert replay["import_revision"] == 8
    assert {
        t.name: connection.scalar(sa.select(sa.func.count()).select_from(t))
        for t in m.metadata.sorted_tables
    } == before
    assert (
        connection.scalar(
            sa.select(sa.func.count())
            .select_from(m.activity_versions)
            .where(m.activity_versions.c.note_context.is_(None))
        )
        == 0
    )
    assert import_backup(connection, backup) == replay


@pytest.mark.database
def test_replay_preserves_existing_note_metadata_and_only_fills_null(imported):
    from app.import_node import import_backup

    connection, backup, report = imported
    versions = (
        connection.execute(sa.select(m.activity_versions).limit(2)).mappings().all()
    )
    retained = {
        **versions[0]["note_context"],
        "agent_run_id": "historical-run",
        "related_notices": [{"id": "historical-notice"}],
        "historical": True,
    }
    connection.execute(
        m.activity_versions.update()
        .where(m.activity_versions.c.id == versions[0]["id"])
        .values(note_context=retained)
    )
    connection.execute(
        m.activity_versions.update()
        .where(m.activity_versions.c.id == versions[1]["id"])
        .values(note_context=sa.null())
    )
    connection.execute(
        m.import_batches.update().values(report={**report, "import_revision": 4})
    )
    assert import_backup(connection, backup)["import_revision"] == 8
    for version, expected in zip(
        versions, (retained, versions[1]["note_context"]), strict=True
    ):
        assert (
            connection.scalar(
                sa.select(m.activity_versions.c.note_context).where(
                    m.activity_versions.c.id == version["id"]
                )
            )
            == expected
        )


@pytest.mark.database
def test_source_reference_migration_removes_only_copied_prose(imported):
    from alembic import command
    from alembic.config import Config

    connection, *_ = imported
    schema = connection.get_execution_options()["schema_translate_map"][None]
    config = Config(str(ROOT / "alembic.ini"))
    config.attributes.update(connection=connection, version_table_schema=schema)
    command.downgrade(config, "0005_activity_note_context")
    version = (
        connection.execute(
            sa.select(m.activity_versions.c.id, m.activity_versions.c.note_context)
        )
        .mappings()
        .first()
    )
    original = {
        **version["note_context"],
        "eligibility": {"source_id": "original-id", "text": "Copied qualification"},
        "shared_eligibility": {
            "source_id": "shared-id",
            "text": "Copied shared qualification",
        },
        "makeup": [{"source_id": "makeup-id", "text": "Copied makeup"}],
        "historical": {"keep": True},
    }
    connection.execute(
        m.activity_versions.update()
        .where(m.activity_versions.c.id == version["id"])
        .values(note_context=original)
    )
    command.upgrade(config, "head")
    expected = {
        **original,
        "eligibility": {"source_id": "original-id"},
        "shared_eligibility": {"source_id": "shared-id"},
        "makeup": [{"source_id": "makeup-id"}],
    }
    assert (
        connection.scalar(
            sa.select(m.activity_versions.c.note_context).where(
                m.activity_versions.c.id == version["id"]
            )
        )
        == expected
    )


@pytest.mark.parametrize(
    "value,expected",
    [
        (2, True),
        (2.0, True),
        (999, True),
        (True, False),
        (1, False),
        (1000, False),
        (2.5, False),
        ("2", False),
        (None, False),
    ],
)
def test_original_table_spans_follow_node_integer_rules(value, expected):
    from app.main import valid_span

    assert valid_span(value) is expected


@pytest.mark.database
@pytest.mark.parametrize("available", [True, False])
def test_qualification_and_makeup_use_only_current_original_blocks(
    imported, settings, available
):
    connection, *_ = imported
    version = connection.execute(sa.select(m.activity_versions)).mappings().first()
    link = (
        connection.execute(
            sa.select(m.activity_blocks).where(
                m.activity_blocks.c.activity_version_id == version["id"]
            )
        )
        .mappings()
        .first()
    )
    reference = {
        "source_id": link["source_id"]
        if available
        else "historical-only-qualification",
        "text": "UntrustedCopyNeverShown",
    }
    context = {
        **version["note_context"],
        "eligibility": reference,
        "shared_eligibility": reference,
        "makeup": [reference],
    }
    connection.execute(
        m.activity_versions.update()
        .where(m.activity_versions.c.id == version["id"])
        .values(note_context=context)
    )
    connection.execute(
        m.original_blocks.update()
        .where(m.original_blocks.c.id == link["block_id"])
        .values(text="CurrentOriginalOnly <script>source</script>")
    )
    if not available:
        historical = {
            **version,
            "id": "qualification-history",
            "result_fingerprint": "historical",
        }
        connection.execute(m.activity_versions.insert().values(historical))
        connection.execute(
            m.activity_blocks.insert().values(
                {
                    **link,
                    "activity_version_id": historical["id"],
                    "source_id": reference["source_id"],
                }
            )
        )
    app = create_app(settings, clock=lambda: FIXED_NOW)
    app.dependency_overrides[search_connection] = lambda: connection
    with TestClient(app) as client:
        note = client.get("/api/activities/" + version["activity_id"]).json()
        for value in [note["eligibility"], note["shared_eligibility"], *note["makeup"]]:
            assert value["text"] == (
                "CurrentOriginalOnly <script>source</script>"
                if available
                else "未載明／待確認"
            )
            assert bool(value["evidence"]) is available
        page = client.get("/activities/" + version["activity_id"])
        summary = BeautifulSoup(page.text, "html.parser").select_one(".note-summary")
        assert "UntrustedCopyNeverShown" not in page.text
        assert bool(summary and "CurrentOriginalOnly" in summary.text) is available
        if available:
            assert not summary.select("script")
        else:
            assert (
                "參加資格" not in [dt.text for dt in summary.select("dt")]
                if summary
                else True
            )


@pytest.mark.database
def test_missing_fact_order_warns_and_places_facts_last_deterministically(
    imported, caplog
):
    connection, *_ = imported
    fact = connection.execute(sa.select(m.facts)).mappings().first()
    version = (
        connection.execute(
            sa.select(m.activity_versions).where(
                m.activity_versions.c.id == fact["activity_version_id"]
            )
        )
        .mappings()
        .one()
    )
    original = activity_note(connection, version["activity_id"], now=FIXED_NOW)
    method = next(v for v in original["methods"] if v["id"] == fact["method_id"])
    removed = [v["id"] for v in method["facts"][:2]]
    assert len(removed) == 2
    context = {
        **version["note_context"],
        "fact_order": [
            fid for fid in version["note_context"]["fact_order"] if fid not in removed
        ],
    }
    connection.execute(
        m.activity_versions.update()
        .where(m.activity_versions.c.id == version["id"])
        .values(note_context=context)
    )
    updated = activity_note(connection, version["activity_id"], now=FIXED_NOW)
    actual = next(v for v in updated["methods"] if v["id"] == method["id"])
    assert [v["id"] for v in actual["facts"]] == [
        v["id"] for v in method["facts"] if v["id"] not in removed
    ] + sorted(removed)
    warnings = [r for r in caplog.records if "absent from fact_order" in r.message]
    assert len(warnings) == 1 and warnings[0].levelname == "WARNING"
    assert all(fid in warnings[0].message for fid in removed)


def test_home_unexpected_error_is_chinese_html(settings, monkeypatch, caplog):
    import app.main as main_module

    def failure(*args, **kwargs):
        raise RuntimeError("private note failure")

    app = create_app(settings)
    app.dependency_overrides[search_connection] = lambda: object()
    monkeypatch.setattr(main_module, "search_catalog", failure)
    with TestClient(app, raise_server_exceptions=False) as client:
        page = client.get("/")
    assert page.status_code == 500 and "text/html" in page.headers["content-type"]
    assert "頁面暫時無法使用，請稍後再試" in page.text
    assert (
        "Internal server error" not in page.text
        and "private note failure" not in page.text
    )
    assert any(
        r.exc_info and "Unhandled request error" in r.message for r in caplog.records
    )


@pytest.mark.parametrize("path", ["/activities/example", "/api/activities/example"])
def test_note_query_failures_log_traceback_and_hide_details(settings, caplog, path):
    from unittest.mock import MagicMock

    from sqlalchemy.engine import Connection, Engine
    from sqlalchemy.exc import OperationalError

    from app.db import Database

    engine = MagicMock(spec=Engine)
    connection = MagicMock(spec=Connection)
    engine.connect.return_value.__enter__.return_value = connection
    error = OperationalError(
        "SELECT private note", {}, RuntimeError("private driver details")
    )
    connection.execute.side_effect = error
    with TestClient(create_app(settings, database=Database(engine))) as client:
        response = client.get(path)
    assert response.status_code == 503 and "private driver details" not in response.text
    if path.startswith("/api/"):
        assert response.json() == {"detail": "活動頁面暫時無法使用，請稍後再試"}
    else:
        assert "text/html" in response.headers["content-type"]
        assert "活動頁面暫時無法使用，請稍後再試" in response.text
    assert any(r.exc_info and r.exc_info[1] is error for r in caplog.records)


@pytest.mark.database
@pytest.mark.parametrize("stale", [False, True])
@pytest.mark.parametrize(
    "kind,field,label", [("reward", "rewards", "獎勵"), ("costs", "costs", "費用")]
)
def test_manual_overlay_and_banners_do_not_persist_review_flags(
    imported, settings, stale, kind, field, label
):
    connection, *_ = imported
    fact = (
        connection.execute(
            sa.select(m.facts).where(
                m.facts.c.kind == kind, m.facts.c.activity_id.like("agent-%")
            )
        )
        .mappings()
        .first()
    )
    aid, mid = fact["activity_id"], fact["method_id"]
    from app.corrections import append_version

    management = activity_note(connection, aid, now=FIXED_NOW, for_manage=True)[
        "management"
    ]
    managed_method = next(v for v in management["methods"] if v["id"] == mid)
    baseline = next(v for v in managed_method["fields"] if v["key"] == field)["current"]
    if stale:
        baseline = {**baseline, "version": "old"}
    version_id = append_version(
        connection,
        aid,
        mid,
        field,
        "save",
        "個人 <script>修正</script>",
        baseline,
        managed_method["title"],
    )
    connection.execute(
        m.activities.update()
        .where(m.activities.c.id == aid)
        .values(needs_reanalysis=True)
    )
    app = create_app(settings, clock=lambda: FIXED_NOW)
    app.dependency_overrides[search_connection] = lambda: connection
    with TestClient(app) as client:
        page = client.get("/activities/" + aid)
        assert (
            "個人修正" in page.text and "&lt;script&gt;修正&lt;/script&gt;" in page.text
        )
        assert ("來源或自動摘要已變更，請核對個人修正" in page.text) is stale
        assert (
            "這個活動缺少可引用的官方原文，內容僅供瀏覽，不能作為回答依據" in page.text
        )
        note = client.get("/api/activities/" + aid).json()
        section = next(v for v in note["methods"] if v["id"] == mid)
        assert not any(
            not f["manual"] and f["label"] == label for f in section["facts"]
        )
    stored = (
        connection.execute(
            sa.select(m.correction_versions).where(
                m.correction_versions.c.id == version_id
            )
        )
        .mappings()
        .one()
    )
    assert stored["baseline"] == baseline
    assert "needs_review" not in stored


@pytest.mark.database
def test_current_facts_tables_fallback_and_incomplete_status(imported, settings):
    connection, _, report = imported
    app = create_app(settings, clock=lambda: FIXED_NOW)
    app.dependency_overrides[search_connection] = lambda: connection
    incomplete = (
        connection.execute(
            sa.select(m.facts.c.activity_id).where(
                m.facts.c.activity_id.like("agent-%")
            )
        )
        .scalars()
        .first()
    )
    version = (
        connection.execute(
            sa.select(m.activity_versions).where(
                m.activity_versions.c.activity_id == incomplete
            )
        )
        .mappings()
        .first()
    )
    run_id = version["note_context"]["agent_run_id"]
    connection.execute(
        m.processing_runs.update()
        .where(m.processing_runs.c.id == run_id)
        .values(outcome="failed")
    )
    fact = (
        connection.execute(
            sa.select(m.facts).where(m.facts.c.activity_id == incomplete)
        )
        .mappings()
        .first()
    )
    block_id = connection.execute(
        sa.select(m.activity_blocks.c.block_id).where(
            m.activity_blocks.c.activity_version_id == version["id"],
            m.activity_blocks.c.source_id == fact["source_id"],
        )
    ).scalar_one()
    context = {
        **version["note_context"],
        "eligibility": {
            "text": "資格 <script>待核對</script>",
            "source_id": fact["source_id"],
        },
        "makeup": [
            {"text": "補完規則 <b>另有條件</b>", "source_id": fact["source_id"]}
        ],
    }
    connection.execute(
        m.activity_versions.update()
        .where(m.activity_versions.c.id == version["id"])
        .values(note_context=context)
    )
    connection.execute(
        m.original_blocks.update()
        .where(m.original_blocks.c.id == block_id)
        .values(
            text="<script>official</script>",
            structure={
                "cells": [
                    [
                        {
                            "text": "<b>表頭</b>",
                            "heading": True,
                            "colspan": 2,
                            "rowspan": 3,
                        },
                        {"text": "unsafe", "colspan": 1000, "rowspan": True},
                    ]
                ]
            },
        )
    )
    historical = dict(version)
    historical.update(id="note-historical", result_fingerprint="old")
    connection.execute(m.activity_versions.insert().values(historical))
    connection.execute(
        m.method_versions.insert().values(
            method_id=fact["method_id"],
            activity_version_id="note-historical",
            activity_id=fact["activity_id"],
            snapshot_id=fact["snapshot_id"],
        )
    )
    old_link = dict(
        connection.execute(
            sa.select(m.activity_blocks).where(
                m.activity_blocks.c.activity_version_id == version["id"],
                m.activity_blocks.c.source_id == fact["source_id"],
            )
        )
        .mappings()
        .one()
    )
    old_link["activity_version_id"] = "note-historical"
    connection.execute(m.activity_blocks.insert().values(old_link))
    old_fact = dict(fact)
    old_fact.update(
        id="note-old-fact",
        activity_version_id="note-historical",
        text="HistoricalNeverDisplayed",
    )
    connection.execute(m.facts.insert().values(old_fact))
    with TestClient(app) as client:
        page = client.get("/activities/" + incomplete)
        assert "整理未完成，請核對原文" in page.text
        assert "資格 &lt;script&gt;待核對&lt;/script&gt;" not in page.text
        assert "補完規則 &lt;b&gt;另有條件&lt;/b&gt;" not in page.text
        assert "&lt;script&gt;official&lt;/script&gt;" in page.text
        assert "HistoricalNeverDisplayed" not in page.text
        soup = BeautifulSoup(page.text, "html.parser")
        th = soup.select_one('th[colspan="2"][rowspan="3"]')
        assert th and th.text == "<b>表頭</b>" and not th.select("b")
        assert not soup.select('[colspan="1000"], [rowspan="True"]')
        empty = client.get("/activities/agent-c206bf909997ea0c51d26569")
        assert "活動摘要尚未完成" in empty.text
        originals = BeautifulSoup(empty.text, "html.parser").select(
            "details.official-originals"
        )
        assert originals and all(not d.has_attr("open") for d in originals)
        assert all(d.select("[data-source-id]") for d in originals)
