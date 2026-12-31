import base64
import hashlib
import json
import sys
from collections import Counter
from copy import deepcopy
from datetime import UTC, date, datetime
from uuid import uuid4

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy.exc import IntegrityError

from app import import_node as importer
from app import models as m
from app.config import ROOT
from app.corrections import append_version, node_edits
from app.import_node import answer_evidence, import_backup
from app.node_backup.backup import Backup
from app.node_backup.catalog import load_catalog
from app.node_backup.html import fingerprint, original_blocks
from app.node_backup.prepare import prepare
from app.periods import FIXED_NOW, activity_state, database_state, timeline
from app.row_builder import append_periods

SNAPSHOT = ROOT / "data/eval/node-expanded-2026-11-23T09-44-41-593Z.json"
SNAPSHOT_SHA = "85dbe16acdea772f6847f5dd3116069497d8a0673474923162afe78c0b0c38ad"


def test_all_prepared_rows_and_report_match_pre_refactor_hash(frozen_backup):
    def canonical(value):
        if isinstance(value, bytes):
            return {"$bytes": value.hex()}
        if isinstance(value, datetime):
            return {"$datetime": value.isoformat()}
        if isinstance(value, date):
            return {"$date": value.isoformat()}
        if isinstance(value, tuple):
            return {"$tuple": [canonical(v) for v in value]}
        if isinstance(value, list):
            return [canonical(v) for v in value]
        if isinstance(value, dict):
            pairs = [[canonical(k), canonical(v)] for k, v in value.items()]
            pairs.sort(
                key=lambda pair: json.dumps(pair[0], ensure_ascii=False, sort_keys=True)
            )
            return {"$dict": pairs}
        return value

    def digest(value):
        output = json.dumps(
            canonical(value),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
        return hashlib.sha256(output.encode("utf-8")).hexdigest()

    prepared = prepare(frozen_backup)
    # New external references are empty and are not part of legacy source data.
    assert prepared[0].pop("cash_slot_names") == {}
    assert prepared[1]["counts"].pop("cash_slot_names") == 0
    assert "cash_slot_corrections" not in prepared[0]
    assert "calendar_exports" not in prepared[0]
    assert prepared[0].pop("recurrence_anchors") == {}
    assert prepared[1]["counts"].pop("recurrence_anchors") == 0
    for table in (
        "infographic_images",
        "infographic_defaults",
        "infographic_palettes",
        "routine_matches",
        "routine_choices",
    ):
        assert prepared[0].pop(table) == {}
        assert prepared[1]["counts"].pop(table) == 0
    assert digest(prepared) == (
        "41a9e8cdfb1dd183e28d4e9bef7e073d0ca9a9ae07911004fa858fdc593ac01b"
    )
    # Issue 42 E changes only these two cached types in the frozen import.
    changed = []
    for reward in prepared[0]["rewards"].values():
        if reward["name"] in {"園藝師露希妲機器人交換券", "深淵傭兵機器人交換券"}:
            assert reward["search_context"]["type"] == "外觀與收藏"
            reward["search_context"]["type"] = "其他"
            changed.append(reward["name"])
    assert sorted(changed) == ["園藝師露希妲機器人交換券", "深淵傭兵機器人交換券"]
    # Captured from d4a6cb1 before extracting the row builder, including HTML bytes.
    assert digest(prepared) == (
        "d5f034ca2a70b1810c1360b2f329ee360f5ffea1b955fb5078d6f6af89c615ac"
    )


def test_unparsed_period_retains_source_presence_without_available_block():
    records = []
    append_periods(
        lambda table, record: records.append(record),
        "activity",
        "snapshot",
        "version",
        {},
        {"claim": {"source": {"id": "missing", "text": "Announced later"}}},
    )
    claim = next(row for row in records if row["kind"] == "claim")
    assert claim["source_id"] is None
    assert claim.get("source_present") is True


def test_reward_without_original_block_is_reported(frozen_backup, monkeypatch):
    import app.row_builder as preparation

    reward = {"source": "missing-block", "name": "Unverifiable reward"}
    monkeypatch.setattr(preparation, "activity_rewards", lambda *args: [reward])
    _, report = prepare(frozen_backup)
    refused = [r for r in report["rejected_facts"] if r["source_id"] == "missing-block"]
    assert refused
    assert all(r["reason"] == "missing_original_block" for r in refused)
    assert all(r["source_id"] == "missing-block" for r in refused)
    assert all(isinstance(r["index"], int) for r in refused)


def test_missing_model_and_original_do_not_double_count_agent_reward_rejections(
    frozen_backup,
):
    item = next(i for i in load_catalog(frozen_backup) if i["template"] == "agent-v1")
    damaged = changed_backup(
        {item["discoverySnapshot"]: b"<main>No recoverable evidence</main>"}
    )
    _, report = prepare(damaged)
    for method in item["methods"]:
        expected = {
            index
            for index, fact in enumerate(method["original_method"]["facts"])
            if fact["kind"] == "reward"
        }
        refused = [
            r
            for r in report["rejected_facts"]
            if r["method_id"] == method["id"] and r["kind"] == "reward"
        ]
        assert len(refused) == len(expected)
        assert {r["index"] for r in refused} == expected
    assert all("index" in r for r in report["rejected_facts"])


@pytest.fixture(scope="module")
def frozen_backup():
    if not SNAPSHOT.exists():
        pytest.skip("The private frozen snapshot is unavailable")
    backup = Backup.read(SNAPSHOT)
    assert backup.sha256 == SNAPSHOT_SHA
    return backup


def changed_backup(changes):
    data = json.loads(SNAPSHOT.read_bytes())
    for name, content in changes.items():
        data["files"] = [f for f in data["files"] if f["name"] != name]
        data["files"].append(
            {
                "name": name,
                "sha256": hashlib.sha256(content).hexdigest(),
                "data": base64.b64encode(content).decode(),
            }
        )
    return Backup(json.dumps(data, ensure_ascii=False).encode())


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (b"not json", "UTF-8 JSON"),
        (b"{}", "format"),
        (b'{"format":"maplestory-notices-backup","version":2,"files":[]}', "version"),
        (
            b'{"format":"maplestory-notices-backup","version":true,"files":[]}',
            "version",
        ),
    ],
)
def test_backup_rejects_wrong_format_and_version(data, message):
    with pytest.raises(ValueError, match=message):
        Backup(data)


@pytest.mark.parametrize(
    "case", ["traversal", "duplicate", "checksum", "missing_snapshot"]
)
def test_backup_rejects_invalid_files(case):
    file = {
        "name": "status.json",
        "data": "bnVsbA==",
        "sha256": hashlib.sha256(b"null").hexdigest(),
    }
    data = {"format": "maplestory-notices-backup", "version": 1, "files": [file]}
    if case == "traversal":
        file["name"] = "../.env"
    elif case == "duplicate":
        data["files"].append(file.copy())
    elif case == "checksum":
        file["sha256"] = "0" * 64
    else:
        content = b'{"snapshot":"19129-missing.html"}'
        file.update(
            name="activity-source.json",
            data=base64.b64encode(content).decode(),
            sha256=hashlib.sha256(content).hexdigest(),
        )
    with pytest.raises(ValueError):
        Backup(json.dumps(data).encode())


def test_cli_cannot_overwrite_its_input_or_select_native_database(
    tmp_path, monkeypatch
):
    path = tmp_path / "input.json"
    content = b'{"format":"maplestory-notices-backup","version":1,"files":[]}'
    path.write_bytes(content)
    monkeypatch.setattr(
        sys,
        "argv",
        ["import_node", str(path), "--database", "maple_py", "--report", str(path)],
    )
    with pytest.raises(SystemExit) as error:
        importer.main()
    assert error.value.code == 2 and path.read_bytes() == content
    monkeypatch.setattr(
        sys, "argv", ["import_node", str(path), "--database", "maple_native"]
    )
    with pytest.raises(SystemExit) as error:
        importer.main()
    assert error.value.code == 2


def test_catalog_preserves_every_node_identity_and_method_source_relationship(
    frozen_backup,
):
    items = load_catalog(frozen_backup)
    # Hashes from the read-only Node comparison; no source text is committed.
    assert (
        fingerprint(sorted(i["id"] for i in items))
        == "841c075b094abe17bcb139ff948641597102d181afd66feb9e6fb8d33391a376"
    )
    assert (
        fingerprint(
            sorted(
                [method["id"], item["id"]]
                for item in items
                for method in item["methods"]
                if method["kind"] == "method"
            )
        )
        == "7dfb93df8e5ba113bc3f30d5452eaf935b9deb8b40a8156192aa9afe4c542fca"
    )
    links = sorted(
        [method["id"], source, role]
        for item in items
        for method in item["methods"]
        if method["kind"] == "method"
        for role, key in [("own", "sourceIds"), ("shared", "sharedSourceIds")]
        for source in method.get(key, [])
    )
    assert (
        fingerprint(links)
        == "8cdeb5433c39d4b6b21921d03ba72306622f7ebae53ef8ac803a07830d6eeda2"
    )


def test_original_html_excludes_active_content_and_retains_tables_and_images():
    html = (
        "<main><h1>Event</h1><script>not evidence</script>"
        "<p>Original text</p><table><tr><td>"
        '<img src="https://tw.hicdn.beanfun.com/a.png"></td></tr></table></main>'
    )
    blocks = original_blocks(html, "https://maplestory.beanfun.com/bulletin?bid=1")
    assert [b.get("text") for b in blocks] == ["Event", "Original text", None]
    assert "not evidence" not in json.dumps(blocks)
    assert "a.png" in json.dumps(blocks[-1]["table"])


def test_every_agent_snapshot_matches_node_original_block_ids_and_content(
    frozen_backup,
):
    def canonical_block(value):
        if isinstance(value, list):
            return [canonical_block(v) for v in value]
        if isinstance(value, dict):
            # Both parsers represent absent span attributes; ignore that encoding.
            return {
                k: canonical_block(v)
                for k, v in value.items()
                if not (k in {"colspan", "rowspan"} and v in {None, 0})
            }
        return value

    oracle = json.loads(
        (ROOT / "tests/fixtures/node_agent_original_blocks.json").read_text(
            encoding="utf-8"
        )
    )
    assert oracle["backup_sha256"] == frozen_backup.sha256
    agents = [i for i in load_catalog(frozen_backup) if i["template"] == "agent-v1"]
    assert len(agents) == oracle["activities"] == 44
    snapshots = {i["discoverySnapshot"]: i["officialUrl"] for i in agents}
    assert set(snapshots) == set(oracle["snapshots"])
    assert len(snapshots) == 15
    for name, url in snapshots.items():
        blocks = original_blocks(frozen_backup.text(name), url)
        expected = oracle["snapshots"][name]
        assert len(blocks) == expected["blocks"], name
        canonical = json.dumps(
            canonical_block(blocks),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        assert hashlib.sha256(canonical.encode()).hexdigest() == expected["sha256"], (
            name
        )


def test_periods_follow_clock_precision_and_do_not_borrow_child_claims(frozen_backup):
    items = load_catalog(frozen_backup)
    school = next(i for i in items if i["title"] == "楓之谷學院")
    parent = next(m for m in school["methods"] if m["title"] == "社團博覽會")
    child = next(m for m in school["methods"] if m["title"] == "戰鬥吧！傳說的回歸")
    assert (
        activity_state(timeline(school, parent, strict_scope=False), FIXED_NOW)
        == "仍可領獎"
    )
    assert activity_state(timeline(school, parent), FIXED_NOW) == "已結束"
    assert activity_state(timeline(school, child), FIXED_NOW) == "仍可領獎"
    claimable = [
        m["id"]
        for i in items
        for m in i["methods"]
        if m["kind"] == "method"
        and activity_state(timeline(i, m), FIXED_NOW) == "仍可領獎"
    ]
    assert claimable == [child["id"]]
    unknown_boundary = {
        "participation": {"start": {"date": "2026-10-22", "exact": None}}
    }
    assert activity_state(unknown_boundary, FIXED_NOW) == "時間待確認"
    assert (
        activity_state(
            {"participation": {"permanent": True}},
            datetime(2030, 1, 1, tzinfo=UTC),
        )
        == "進行中"
    )


def test_manual_node_record_is_imported_as_a_separate_unchanged_overlay(frozen_backup):
    items = load_catalog(frozen_backup)
    item = next(i for i in items if i["template"] != "agent-v1")
    method = next(m for m in item["methods"] if m["kind"] == "method")
    context = [
        s
        for s in item["sources"]
        if s["id"] in method["sourceIds"] + method["sharedSourceIds"]
    ]
    key = fingerprint([item["id"], method["id"]])
    baseline = {
        "version": fingerprint([[s["text"], s.get("rows")] for s in context]),
        "facts": [],
    }
    changed = changed_backup(
        {
            "manual-edits.json": json.dumps(
                {
                    key: {
                        "fields": {
                            "costs": {"text": "Manual override", "baseline": baseline}
                        }
                    }
                }
            ).encode()
        }
    )
    rows, report = prepare(changed)
    records, unmatched = node_edits(
        changed,
        [
            {
                "activity_id": i["id"],
                "method_id": method["id"],
                "method_title": method["title"],
            }
            for i in items
            for method in i["methods"]
        ],
    )
    assert unmatched == 0 and len(records) == 1
    correction = records[0]
    assert (
        correction["text"] == "Manual override" and correction["baseline"] == baseline
    )
    assert report["counts"]["correction_versions"] == 0
    assert all(f["text"] != "Manual override" for f in rows["facts"].values())


@pytest.fixture(scope="module")
def imported_store(frozen_backup, _node_import_template):
    connection, report = _node_import_template
    with connection.begin_nested() as savepoint:
        try:
            yield connection, frozen_backup, deepcopy(report)
        finally:
            savepoint.rollback()


@pytest.fixture
def imported(imported_store):
    connection, *_ = imported_store
    savepoint = connection.begin_nested()
    try:
        yield imported_store
    finally:
        savepoint.rollback()


@pytest.mark.database
def test_all_database_states_match_imported_timelines_at_fixed_clock(imported):
    connection, backup, _ = imported
    checked = 0
    for item in load_catalog(backup):
        expected = activity_state(timeline(item), FIXED_NOW)
        if item["id"] == "agent-c206bf909997ea0c51d26569":
            expected = "進行中"
        if item["id"] == "agent-203ebf2181e519b97a55b6d2":
            expected = "時間待確認"
        assert (
            database_state(connection, item["id"], FIXED_NOW, supplement_notice=False)
            == expected
        ), item["id"]
        for method in item["methods"]:
            if method["kind"] != "method":
                continue
            expected = activity_state(timeline(item, method), FIXED_NOW)
            if item["id"] == "agent-c206bf909997ea0c51d26569":
                expected = "進行中"
            if item["id"] == "agent-203ebf2181e519b97a55b6d2":
                expected = "時間待確認"
            assert (
                database_state(
                    connection,
                    item["id"],
                    FIXED_NOW,
                    method["id"],
                    supplement_notice=False,
                )
                == expected
            ), method["id"]
            checked += 1
    assert checked == 207


@pytest.mark.database
def test_database_unknown_claim_source_does_not_become_ended(imported):
    connection, *_ = imported
    method = connection.execute(sa.select(m.methods)).mappings().first()
    scope = [
        m.periods.c.activity_id == method["activity_id"],
        m.periods.c.method_id == method["id"],
        m.periods.c.reward_id.is_(None),
    ]
    connection.execute(
        m.periods.update()
        .where(*scope)
        .values(data={}, source_id=None, source_present=False)
    )
    connection.execute(
        m.periods.update()
        .where(*scope, m.periods.c.kind == "participation")
        .values(data={"end": {"date": "2026-10-01", "exact": 1790784000000}})
    )
    connection.execute(
        m.periods.update()
        .where(*scope, m.periods.c.kind == "claim")
        .values(source_present=True)
    )
    assert (
        database_state(connection, method["activity_id"], FIXED_NOW, method["id"])
        == "時間待確認"
    )
    connection.execute(
        m.periods.update()
        .where(*scope, m.periods.c.kind == "claim")
        .values(source_present=False)
    )
    assert (
        database_state(connection, method["activity_id"], FIXED_NOW, method["id"])
        == "已結束"
    )
    with pytest.raises(LookupError):
        database_state(connection, method["activity_id"], FIXED_NOW, "missing-method")


@pytest.mark.database
def test_replay_only_fills_missing_page_title_and_preserves_historical_payload(
    imported,
):
    connection, backup, report = imported
    versions = (
        connection.execute(sa.select(m.activity_versions).limit(2)).mappings().all()
    )
    retained = {
        **versions[0]["payload"],
        "page_title": "Historical title",
        "historical": {"keep": True},
    }
    missing = {k: v for k, v in versions[1]["payload"].items() if k != "page_title"}
    missing["historical"] = {"keep": "original"}
    for version, payload in zip(versions, (retained, missing), strict=True):
        connection.execute(
            m.activity_versions.update()
            .where(m.activity_versions.c.id == version["id"])
            .values(payload=payload)
        )
    connection.execute(
        m.import_batches.update().values(report={**report, "import_revision": 2})
    )
    import_backup(connection, backup)
    for version, expected in zip(
        versions,
        (retained, {**missing, "page_title": versions[1]["payload"]["page_title"]}),
        strict=True,
    ):
        assert (
            connection.scalar(
                sa.select(m.activity_versions.c.payload).where(
                    m.activity_versions.c.id == version["id"]
                )
            )
            == expected
        )


@pytest.mark.database
def test_migration_and_replay_restore_legacy_periods_without_duplicate_rows(imported):
    connection, backup, report = imported
    schema = connection.get_execution_options()["schema_translate_map"][None]
    config = Config(str(ROOT / "alembic.ini"))
    config.attributes.update(connection=connection, version_table_schema=schema)
    before = {
        t.name: connection.scalar(sa.select(sa.func.count()).select_from(t))
        for t in m.metadata.sorted_tables
    }
    legacy_report = {k: v for k, v in report.items() if k != "import_revision"}
    connection.execute(m.import_batches.update().values(report=legacy_report))
    command.downgrade(config, "0002_data_model")
    command.upgrade(config, "head")
    method = connection.execute(sa.select(m.methods)).mappings().first()
    with pytest.raises(ValueError, match="Replay the Node backup"):
        database_state(connection, method["activity_id"], FIXED_NOW, method["id"])
    replayed = import_backup(connection, backup)
    assert replayed["import_revision"] == 8
    assert {
        t.name: connection.scalar(sa.select(sa.func.count()).select_from(t))
        for t in m.metadata.sorted_tables
    } == before
    assert (
        connection.scalar(
            sa.select(sa.func.count())
            .select_from(m.periods)
            .where(m.periods.c.source_present.is_(None))
        )
        == 0
    )
    assert import_backup(connection, backup) == replayed
    assert database_state(connection, method["activity_id"], FIXED_NOW, method["id"])
    assert (
        connection.scalar(
            sa.select(sa.func.count())
            .select_from(m.activity_versions)
            .where(m.activity_versions.c.note_context.is_(None))
        )
        == 0
    )


@pytest.mark.database
def test_frozen_import_identity_ownership_counts_and_repeatability(imported):
    connection, backup, report = imported
    assert {k: report["counts"][k] for k in ["notices", "activities", "methods"]} == {
        "notices": 57,
        "activities": 75,
        "methods": 207,
    }
    assert len(report["agent_original_blocks_recovered"]) == 44
    assert report["needs_reanalysis"] == []
    activities = set(connection.execute(sa.select(m.activities.c.id)).scalars())
    methods = dict(
        connection.execute(sa.select(m.methods.c.id, m.methods.c.activity_id)).all()
    )
    sources = set(
        connection.execute(
            sa.select(m.activity_blocks.c.activity_id, m.activity_blocks.c.source_id)
        ).all()
    )
    for line in (
        (ROOT / "eval/questions.jsonl").read_text(encoding="utf-8").splitlines()
    ):
        question = json.loads(line)
        assert set(question["expected_activity_ids"]) <= activities
        for mid in question["expected_method_ids"]:
            assert methods[mid] in question["expected_activity_ids"]
        for aid in question["expected_activity_ids"]:
            for source_id in question["expected_source_ids"]:
                assert (aid, source_id) in sources

    def counts():
        return {
            t.name: connection.execute(
                sa.select(sa.func.count()).select_from(t)
            ).scalar_one()
            for t in m.metadata.sorted_tables
        }

    before = counts()
    assert import_backup(connection, backup) == report
    assert counts() == before
    assert hashlib.sha256(SNAPSHOT.read_bytes()).hexdigest() == SNAPSHOT_SHA
    assert report["vectors_created"] == report["models_called"] == 0
    assert report["manual_edits_present"] is False


@pytest.mark.database
def test_facts_require_complete_metadata_and_same_activity_original_evidence(imported):
    connection, _, report = imported
    assert Counter(f["reason"] for f in report["rejected_facts"])["missing_model"] == 16
    assert (
        connection.execute(
            sa.select(sa.func.count())
            .select_from(m.processing_runs)
            .where(m.processing_runs.c.model.is_(None))
        ).scalar_one()
        == 0
    )
    fact = dict(connection.execute(sa.select(m.facts)).mappings().first())
    other = (
        connection.execute(
            sa.select(m.methods).where(m.methods.c.activity_id != fact["activity_id"])
        )
        .mappings()
        .first()
    )
    invalid = {
        **fact,
        "id": uuid4().hex,
        "activity_id": other["activity_id"],
        "method_id": other["id"],
    }
    with pytest.raises(IntegrityError), connection.begin_nested():
        connection.execute(m.facts.insert().values(invalid))
    with pytest.raises(IntegrityError), connection.begin_nested():
        connection.execute(
            m.processing_runs.insert().values(
                {
                    "id": uuid4().hex,
                    "snapshot_id": fact["snapshot_id"],
                    "provider": "test",
                    "model": None,
                    "processed_at": FIXED_NOW,
                    "input_version": "0" * 64,
                    "output_fingerprint": "0" * 64,
                    "outcome": "test",
                }
            )
        )
    assert all("state" not in table.c for table in [m.activities, m.methods, m.periods])


@pytest.mark.database
@pytest.mark.parametrize("changed_field", ["source", "facts"])
def test_method_baseline_changes_are_computed_without_writing_versions(
    imported, changed_field
):
    from app.notes import activity_note

    connection, *_ = imported
    fact = (
        connection.execute(sa.select(m.facts).where(m.facts.c.kind == "steps"))
        .mappings()
        .first()
    )
    aid, mid = fact["activity_id"], fact["method_id"]
    note = activity_note(connection, aid, now=FIXED_NOW, for_manage=True)
    method = next(v for v in note["management"]["methods"] if v["id"] == mid)
    field = next(v for v in method["fields"] if v["key"] == "steps")
    append_version(
        connection,
        aid,
        mid,
        "steps",
        "save",
        "Manual overlay",
        field["current"],
        method["title"],
    )
    if changed_field == "source":
        source = method["sources"][0]
        sid = connection.scalar(
            sa.select(m.activities.c.snapshot_id).where(m.activities.c.id == aid)
        )
        connection.execute(
            m.original_blocks.update()
            .where(
                m.original_blocks.c.snapshot_id == sid,
                m.original_blocks.c.source_id == source["source_id"],
            )
            .values(text="Revised official evidence")
        )
    else:
        connection.execute(
            m.facts.update()
            .where(m.facts.c.id == fact["id"])
            .values(text="Revised automatic step")
        )
    revised = activity_note(connection, aid, now=FIXED_NOW, for_manage=True)
    section = next(v for v in revised["management"]["methods"] if v["id"] == mid)
    assert next(v for v in section["fields"] if v["key"] == "steps")["changed"]
    assert (
        connection.scalar(sa.select(sa.func.count()).select_from(m.correction_versions))
        == 1
    )


@pytest.mark.database
def test_new_snapshot_retains_history_and_unrecoverable_activity_cannot_answer(
    imported,
):
    connection, backup, _ = imported
    item = next(i for i in load_catalog(backup) if i["template"] == "agent-v1")
    before = (
        connection.execute(
            sa.select(m.activities).where(m.activities.c.id == item["id"])
        )
        .mappings()
        .one()
    )
    assert answer_evidence(connection, item["id"])
    damaged = changed_backup(
        {
            item[
                "discoverySnapshot"
            ]: b"<html><body><p>No recoverable activity evidence</p></body></html>"
        }
    )
    report = import_backup(connection, damaged)
    assert item["id"] in report["needs_reanalysis"]
    assert answer_evidence(connection, item["id"]) == []
    current = (
        connection.execute(
            sa.select(m.activities).where(m.activities.c.id == item["id"])
        )
        .mappings()
        .one()
    )
    assert current["snapshot_id"] != before["snapshot_id"]
    old_bytes = connection.execute(
        sa.select(m.source_snapshots.c.html).where(
            m.source_snapshots.c.id == before["snapshot_id"]
        )
    ).scalar_one()
    assert old_bytes == backup.files[item["discoverySnapshot"]]
    assert (
        connection.execute(
            sa.select(sa.func.count())
            .select_from(m.activity_versions)
            .where(m.activity_versions.c.activity_id == item["id"])
        ).scalar_one()
        == 2
    )


@pytest.mark.database
def test_new_result_on_same_snapshot_keeps_both_versions_and_reviews_overlays(imported):
    connection, backup, _ = imported
    analysis = backup.json("notice-analysis.json")
    entry = next(
        e
        for e in analysis.values()
        if e.get("published") and e.get("settings", {}).get("provider") == "codex"
    )
    item = next(
        i
        for i in load_catalog(backup)
        if i.get("officialUrl") == entry["url"] and i["template"] == "agent-v1"
    )
    original = (
        connection.execute(
            sa.select(m.activities).where(m.activities.c.id == item["id"])
        )
        .mappings()
        .one()
    )
    method = next(m for m in item["methods"] if m["kind"] == "method")
    from app.notes import activity_note

    original_fact = next(
        f
        for f in entry["published"]["notes"][0]["methods"][0]["facts"]
        if f["kind"]
        in {
            "eligibility",
            "steps",
            "reward",
            "rewardChance",
            "costs",
            "limits",
            "payment",
        }
    )
    field_key = {"reward": "rewards", "rewardChance": "probability"}.get(
        original_fact["kind"], original_fact["kind"]
    )
    note = activity_note(connection, item["id"], now=FIXED_NOW, for_manage=True)
    view = next(v for v in note["management"]["methods"] if v["id"] == method["id"])
    baseline = next(v for v in view["fields"] if v["key"] == field_key)["current"]
    append_version(
        connection,
        item["id"],
        method["id"],
        field_key,
        "save",
        "Keep my overlay",
        baseline,
        method["title"],
    )
    original_fact["text"] += " Revised test result."
    changed = changed_backup(
        {"notice-analysis.json": json.dumps(analysis, ensure_ascii=False).encode()}
    )
    import_backup(connection, changed)
    current = (
        connection.execute(
            sa.select(m.activities).where(m.activities.c.id == item["id"])
        )
        .mappings()
        .one()
    )
    assert current["snapshot_id"] == original["snapshot_id"]
    assert current["result_fingerprint"] != original["result_fingerprint"]
    note = activity_note(connection, item["id"], now=FIXED_NOW, for_manage=True)
    view = next(v for v in note["management"]["methods"] if v["id"] == method["id"])
    assert next(v for v in view["fields"] if v["key"] == field_key)["changed"]
    versions = (
        connection.execute(
            sa.select(m.activity_versions.c.id).where(
                m.activity_versions.c.activity_id == item["id"]
            )
        )
        .scalars()
        .all()
    )
    assert len(versions) == 2
    assert set(
        connection.execute(
            sa.select(m.periods.c.activity_version_id).where(
                m.periods.c.activity_id == item["id"]
            )
        ).scalars()
    ) == set(versions)
    assert (
        database_state(connection, item["id"], FIXED_NOW, method["id"]) == "時間待確認"
    )
    assert item["id"] == "agent-203ebf2181e519b97a55b6d2"


@pytest.mark.database
def test_images_and_omitted_second_layer_are_accounted_for(imported):
    connection, backup, report = imported
    assets = connection.execute(sa.select(m.image_assets)).mappings().all()
    assert len(assets) == 25
    for asset in assets:
        assert hashlib.sha256(asset["content"]).hexdigest() == asset["sha256"]
    assert (
        connection.execute(
            sa.select(sa.func.count())
            .select_from(m.image_links)
            .where(m.image_links.c.block_id.is_not(None))
        ).scalar_one()
        > 0
    )
    assert (
        connection.execute(
            sa.select(sa.func.count())
            .select_from(m.image_links)
            .where(m.image_links.c.method_id.is_not(None))
        ).scalar_one()
        > 0
    )
    omitted = report["omitted_second_layer"]
    assert omitted["calendar-exports.json"]["records"] == 1
    assert omitted["jobs.json"]["records"] == 2
    for name, fields in [
        ("schedule.json", 4),
        ("source-update.json", 3),
        ("model-preferences.json", 4),
    ]:
        assert omitted[name]["records"] == 1
        assert omitted[name]["unit"] == "object"
        assert omitted[name]["fields"] == fields
    assert omitted["pending-codex-batch.json"]["records"] == 0
    assert "watches.json" not in omitted
    assert report["watches"] == {"added": 0, "skipped": 0}
    assert report["theme"]["present"] is False
    assert "watches" in m.metadata.tables
    # Python export history is intentionally independent of omitted Node history.
    assert (
        connection.scalar(sa.select(sa.func.count()).select_from(m.calendar_exports))
        == 0
    )
