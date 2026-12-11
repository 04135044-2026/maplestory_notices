"""Read-only plans and atomic restoration with real maple_test backup archives."""

import json
from copy import deepcopy
from uuid import uuid4

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from test_summary_apply import summary_db as summary_db

from app import models as m
from app import notice_registry_repair as repair
from app.config import ROOT
from app.notice_jobs import DiscoveryBusy, batch_gate
from app.periods import FIXED_NOW


def seed(connection, outcome="split", *, history=True):
    nid = "repair-" + uuid4().hex[:12]
    connection.execute(
        m.notices.insert().values(
            id=nid, url="https://example.test/" + nid, title="測試還原", kind="version"
        )
    )
    accepted = dict(
        outcome=outcome,
        matches=[dict(text="原始比對", activities=[])],
        activities=[dict(id="source-activity", title="原活動", change="new")],
    )
    current = dict(outcome="unchanged", activities=[], matches=[], rule_version="v2")
    connection.execute(
        m.notice_registry.insert().values(
            notice_id=nid,
            checked_at=FIXED_NOW,
            attempts=3,
            result=current,
        )
    )
    records = [(2, current), (3, dict(outcome="failed"))]
    if history:
        records.insert(0, (1, accepted))
    for attempt, result in records:
        connection.execute(
            m.notice_imports.insert().values(
                notice_id=nid,
                attempt=attempt,
                checked_at=FIXED_NOW,
                result=result,
            )
        )
    return nid, accepted


def registry(connection, nid):
    return dict(
        connection.execute(
            sa.select(m.notice_registry).where(m.notice_registry.c.notice_id == nid)
        )
        .mappings()
        .one()
    )


def test_restoration_selects_latest_accepted_history_and_changes_only_result(
    summary_db,
):
    connection, *_ = summary_db
    expected = dict(
        seed(connection, outcome)
        for outcome in ["split", "related", "unrecognized", "unmatched"]
    )
    # A later accepted result wins even if its timestamp ties another import.
    nid = next(iter(expected))
    expected[nid] = dict(outcome="split", activities=[], matches=[], marker="newer")
    connection.execute(
        m.notice_imports.insert().values(
            notice_id=nid, attempt=4, checked_at=FIXED_NOW, result=expected[nid]
        )
    )
    before = {nid: registry(connection, nid) for nid in expected}
    reviewed = repair.plan(connection)
    assert reviewed["restore_count"] == reviewed["unchanged_count"] == 4
    assert reviewed["unresolved"] == []
    assert {nid: registry(connection, nid) for nid in expected} == before
    result = repair.restore(connection, reviewed)
    assert result["restored"] == 4 and result["remaining_unchanged"] == 0
    for nid, accepted in expected.items():
        assert registry(connection, nid) == {**before[nid], "result": accepted}


def test_missing_history_is_reported_and_untouched(summary_db):
    connection, *_ = summary_db
    nid, _ = seed(connection, history=False)
    original = registry(connection, nid)
    reviewed = repair.plan(connection)
    assert reviewed["restore_count"] == 0
    assert reviewed["unresolved"][0]["notice_id"] == nid
    result = repair.restore(connection, reviewed)
    assert result["remaining_unchanged"] == 1 and registry(connection, nid) == original


def test_drift_rejects_stale_plan_and_failed_postcheck_rolls_back(
    summary_db, monkeypatch
):
    connection, *_ = summary_db
    nid, _ = seed(connection)
    reviewed = repair.plan(connection)
    connection.execute(
        m.notice_registry.update()
        .where(m.notice_registry.c.notice_id == nid)
        .values(attempts=4)
    )
    with pytest.raises(repair.RepairError, match="differs"):
        repair.restore(connection, reviewed)
    reviewed = repair.plan(connection)
    original = registry(connection, nid)
    real_plan = repair.plan
    calls = []

    def invalid_after(conn):
        result = real_plan(conn)
        calls.append(True)
        if len(calls) == 2:
            result["counts"] = {**result["counts"], "activities": -1}
        return result

    monkeypatch.setattr(repair, "plan", invalid_after)
    with pytest.raises(repair.RepairError, match="Post-write"):
        with connection.begin_nested():
            repair.restore(connection, reviewed)
    assert registry(connection, nid) == original


@pytest.fixture
def committed_schema(test_database):
    schema = "py_test_" + uuid4().hex
    engine = test_database.engine
    try:
        with engine.begin() as connection:
            connection.execute(sa.schema.CreateSchema(schema))
            config = Config(str(ROOT / "alembic.ini"))
            config.attributes.update(connection=connection, version_table_schema=schema)
            command.upgrade(config, "head")
            connection = connection.execution_options(
                schema_translate_map={None: schema}
            )
            seed(connection, "related")
            seed(connection, "unrecognized")
            seed(connection, "split")
        yield engine, schema
    finally:
        with engine.begin() as connection:
            connection.execute(
                sa.schema.DropSchema(schema, cascade=True, if_exists=True)
            )


def test_real_dry_run_and_apply_with_readable_pg_dump(committed_schema, tmp_path):
    engine, schema = committed_schema
    dry = tmp_path / "dry"
    planned = repair.run(engine, engine.url, schema, dry)
    document = json.loads((dry / "plan.json").read_text(encoding="utf-8"))
    assert document["plan"] == planned and planned["restore_count"] == 3
    with repair.transaction(engine, schema, readonly=True) as connection:
        assert connection.scalar(sa.text("SHOW transaction_read_only")) == "on"
        assert repair.plan(connection) == planned
    applied = tmp_path / "apply"
    result = repair.run(
        engine, engine.url, schema, applied, apply=True, reviewed=planned
    )
    assert result["restored"] == 3 and result["remaining_unchanged"] == 0
    assert result["counts"] == planned["counts"]
    assert result["backup"]["readable"]
    assert (applied / "notice_registry.dump").stat().st_size > 0
    assert (
        json.loads((applied / "apply-attempt.json").read_text())["state"] == "applied"
    )
    with pytest.raises(repair.RepairError, match="already attempted"):
        repair.run(engine, engine.url, schema, applied, apply=True, reviewed=planned)


def test_backup_failure_and_busy_gate_prevent_writes(committed_schema, tmp_path):
    engine, schema = committed_schema
    reviewed = repair.run(engine, engine.url, schema, tmp_path / "dry")

    def unavailable(*args):
        raise RuntimeError("backup failed")

    with pytest.raises(RuntimeError, match="backup failed"):
        repair.run(
            engine,
            engine.url,
            schema,
            tmp_path / "failed",
            apply=True,
            reviewed=reviewed,
            backup=unavailable,
        )
    with batch_gate(engine):
        with pytest.raises(DiscoveryBusy):
            repair.run(
                engine,
                engine.url,
                schema,
                tmp_path / "busy",
                apply=True,
                reviewed=reviewed,
                backup=lambda *a: {"readable": True},
            )
    with repair.transaction(engine, schema, readonly=True) as connection:
        assert repair.plan(connection) == reviewed


def test_plan_scope_and_apply_preconditions(committed_schema, tmp_path):
    engine, schema = committed_schema
    with pytest.raises(repair.RepairError, match="requires"):
        repair.run(engine, engine.url, schema, tmp_path / "empty", apply=True)
    with pytest.raises(repair.RepairError, match="Custom schemas"):
        repair.run(
            engine, engine.url, "public; DROP TABLE notices", tmp_path / "unsafe"
        )
    plan = repair.run(engine, engine.url, schema, tmp_path / "dry")
    with pytest.raises(repair.RepairError, match="already exists"):
        repair.run(engine, engine.url, schema, tmp_path / "dry")
    altered = deepcopy(plan)
    altered["counts"]["rewards"] += 1
    with pytest.raises(repair.RepairError, match="differs"):
        repair.run(
            engine, engine.url, schema, tmp_path / "stale", apply=True, reviewed=altered
        )
