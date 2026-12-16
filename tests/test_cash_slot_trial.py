"""Private trial commits one manual version and rolls back incomplete reimports."""

import json
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from test_cash_slots import export
from test_summary_apply import summary_db as summary_db
from test_term_rules import insert_rewards

from app import models as m
from app.reward_class_store import apply_models
from app.term_store import load_terms
from maintenance import cash_slot_trial as trial


def fixture(conn, tmp_path):
    insert_rewards(conn, ["啾啾漢堡服裝", "星光"])
    apply_models(
        conn,
        [dict(name=n, fine="點裝") for n in ("啾啾漢堡服裝", "星光")],
        model="fixture",
        prompt_version="fixture",
    )
    path = export(tmp_path, [("Weapon", "1700001", "星光")])

    @contextmanager
    def transaction():
        with conn.begin_nested():
            yield conn

    target = SimpleNamespace(engine=SimpleNamespace(begin=transaction))
    output = tmp_path / "output"
    output.mkdir()
    return target, output, path


def test_trial_import_manual_reimport_preserves_all_other_content(summary_db, tmp_path):
    conn, *_ = summary_db
    target, output, path = fixture(conn, tmp_path)
    protected = [
        t
        for t in m.metadata.sorted_tables
        if t.name not in {"cash_slot_names", "cash_slot_corrections"}
    ]
    before = trial.inventory(conn, protected)
    state = dict(schema="fixture", phase="restored; preparing imports")
    trial.finish(target, output, path, state)
    result = json.loads((output / "result.json").read_text(encoding="utf-8"))
    assert result["unchanged"] == before == trial.inventory(conn, protected)
    assert result["manual"] == dict(
        name="啾啾漢堡服裝",
        version=1,
        slot="套服",
        previous=dict(slot="套組", method="set"),
    )
    assert result["manual_preserved"] and result["repeat_identical"]
    assert result["classifications_identical"]
    assert load_terms(conn).cash_slot("啾啾漢堡服裝") == dict(
        slot="套服", method="manual"
    )
    verified = json.loads((output / "verified.json").read_text(encoding="utf-8"))
    assert verified["final_tables"] == trial.inventory(conn, m.metadata.sorted_tables)
    assert state["phase"] == "complete"


def test_failed_reimport_rolls_back_first_import_and_manual_version(
    summary_db, tmp_path, monkeypatch
):
    conn, *_ = summary_db
    target, output, path = fixture(conn, tmp_path)
    before = trial.inventory(conn, m.metadata.sorted_tables)
    real_import = trial.import_export
    calls = []

    def fail_second(*args, **kwargs):
        calls.append(True)
        if len(calls) == 2:
            raise RuntimeError("Simulated second import failure")
        return real_import(*args, **kwargs)

    monkeypatch.setattr(trial, "import_export", fail_second)
    state = dict(schema="fixture", phase="restored; preparing imports")
    with pytest.raises(RuntimeError, match="second import failure"):
        trial.finish(target, output, path, state)
    assert before == trial.inventory(conn, m.metadata.sorted_tables)
    assert state["phase"] == "restored; preparing imports"
    assert not (output / "verified.json").exists()
    assert not (output / "result.json").exists()
    assert (
        conn.scalar(sa.select(sa.func.count()).select_from(m.cash_slot_corrections))
        == 0
    )
