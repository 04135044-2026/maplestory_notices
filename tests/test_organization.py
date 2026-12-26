"""Offline org-v1 generation, validation, state and HTTP contract checks."""

from datetime import datetime

import pytest
from fastapi.testclient import TestClient
from test_player_qa import FakeChat, generator

from app.note_fields import AGENT_LABELS
from app.organization import (
    OrganizedFact,
    notice_result,
    organize_method,
)
from app.organization_eval import OrganizationService, create_app, review_sample
from app.qa_models import ModelError

NOW = datetime.fromisoformat("2026-10-22T04:00:00+00:00")


def context():
    return {
        "method_id": "m",
        "notice_title": "Synthetic notice",
        "method_name": "Synthetic method",
        "activity_name": "Synthetic activity",
        "blocks": [
            {"id": "b", "text": "活動日期：2026/10/01 ~ 2026/11/01"},
            {"id": "table", "text": "獎勵 | 數量\n測試幣 | 10", "kind": "table"},
            {"id": "image", "text": "", "kind": "image"},
        ],
    }


def output(facts=None, **kwargs):
    return {
        "complete": True,
        "missing_information": "",
        "facts": facts
        or [
            {
                "kind": "participation",
                "text": "2026/10/01 ~ 2026/11/01",
                "block_ids": ["b"],
            },
            {"kind": "reward", "text": "測試幣", "block_ids": ["table"]},
        ],
        **kwargs,
    }


def run(value):
    model = FakeChat(outputs=[value], calls=[])
    return organize_method(generator(model), context(), NOW), model


def test_all_existing_fact_kinds_and_structured_table_citation():
    kinds = OrganizedFact.model_json_schema()["properties"]["kind"]["enum"]
    assert set(kinds) == set(AGENT_LABELS)
    result, model = run(output())
    assert result["complete"] and result["success"]
    assert result["facts"][1]["block_ids"] == ["table"]
    assert result["cited_date"] and not result["time_uncertain"]
    schema = model.calls[0][1]["schema"]
    assert schema["title"] == "OrganizedMethod"
    assert result["trace"]["prompt_version"] == "org-v1"


def test_invalid_id_rejects_whole_fact_and_preserves_raw_output():
    value = output()
    value["facts"][1]["block_ids"].append("made-up")
    result, _ = run(value)
    assert len(result["facts"]) == len(result["rejected_facts"]) == 1
    assert result["invalid_block_ids"] == ["made-up"]
    assert result["output"] == value and not result["complete"]


def test_missing_labelled_period_and_uncertain_prevent_complete():
    result, _ = run(
        output(
            [
                {
                    "kind": "uncertain",
                    "text": "圖片未能確認獎勵。",
                    "block_ids": ["image"],
                }
            ]
        )
    )
    assert result["success"] and not result["complete"] and result["uncertain"]
    assert result["missing_periods"] == [{"kind": "participation", "block_id": "b"}]


@pytest.mark.parametrize(
    "value",
    [
        output([{"kind": "unknown", "text": "x", "block_ids": ["b"]}]),
        output([{"kind": "reward", "text": "x", "block_ids": []}]),
        {"complete": True},
    ],
)
def test_malformed_structured_output_fails_without_retry(value):
    result, model = run(value)
    assert not result["success"] and len(model.calls) == 1
    assert result["trace"]["generation_attempts"][0]["output_received"]


def test_unparseable_period_is_retained():
    result, _ = run(
        output([{"kind": "participation", "text": "另行公告", "block_ids": ["b"]}])
    )
    assert result["period_parses"][0]["parsed"] == {"source": {"text": "另行公告"}}
    assert result["time_uncertain"]


def test_notice_states_and_timeout_flag():
    success, _ = run(output())
    partial, _ = run(output(complete=False))
    failed, _ = run(ModelError(422))
    timeout, _ = run(TimeoutError())
    assert notice_result("s", [success])["state"] == "complete"
    assert notice_result("s", [partial])["state"] == "partial"
    assert notice_result("s", [success, failed])["state"] == "partial"
    assert notice_result("s", [failed])["state"] == "failed"
    assert notice_result("s", [timeout])["timed_out"]
    assert notice_result("s", [timeout])["state"] == "failed"


def test_split_failure_never_calls_model_and_http_contract(tmp_path):
    model = FakeChat(outputs=[], calls=[])
    service = OrganizationService({"empty": []}, generator(model), tmp_path, NOW)
    client = TestClient(create_app(service, {"schema_version": 1}))
    result = client.post("/eval/organize", json={"source_id": "empty"})
    assert result.status_code == 200
    assert result.json()["state"] == "failed" and result.json()["split_failed"]
    assert model.calls == []
    assert client.post("/eval/organize", json={"source_id": "other"}).status_code == 404
    assert (
        client.post(
            "/eval/organize", json={"source_id": "empty", "gold": []}
        ).status_code
        == 422
    )


def test_recovery_reuses_success_and_never_retries_received_output(tmp_path):
    model = FakeChat(outputs=[output(), {"complete": True}], calls=[])
    contexts = {"s": [context(), {**context(), "method_id": "m2"}]}
    service = OrganizationService(contexts, generator(model), tmp_path, NOW)
    first = service.organize("s")
    assert first["state"] == "partial" and len(model.calls) == 2
    resumed = OrganizationService(contexts, generator(model), tmp_path, NOW)
    assert resumed.organize("s") == first
    assert len(model.calls) == 2


def test_timeout_service_recovery_is_persisted(tmp_path):
    model = FakeChat(outputs=[TimeoutError(), output()], calls=[])
    service = OrganizationService({"s": [context()]}, generator(model), tmp_path, NOW)
    assert service.organize("s")["state"] == "complete"
    assert len(service.recovery.history) == 1
    assert service.recovery.details[0]["recovery_round"] == 1


def test_sample_has_every_notice_and_is_reproducible(tmp_path):
    notices = [
        {
            "source_id": str(i),
            "output": [{"method_id": f"{i}-{j}", "input": context()} for j in range(3)],
        }
        for i in range(17)
    ]
    review_sample(notices, tmp_path)
    original = (tmp_path / "review-sample.json").read_bytes()
    review_sample(notices, tmp_path)
    assert original == (tmp_path / "review-sample.json").read_bytes()
    import json

    sample = json.loads(original)
    assert len(sample) == 20 and len({m["source_id"] for m in sample}) == 17


def test_generator_passes_schema_to_fake_chat():
    result, _ = run(output())
    assert result["trace"]["actual_model"] == "fake-version"


@pytest.mark.database
def test_frozen_split_persists_official_method_evidence_in_private_schema(
    private_trial_inputs,
    test_database,
):
    from uuid import uuid4

    import sqlalchemy as sa
    from alembic import command
    from alembic.config import Config

    from app import models as m
    from app.config import ROOT
    from app.organization_eval import frozen_sources, prepare
    from app.qa_evidence import evidence
    from app.row_writer import write_rows

    backup, sources = frozen_sources()
    rows = prepare(backup, sources)
    schema = "py_test_" + uuid4().hex
    with test_database.engine.connect() as conn:
        transaction = conn.begin()
        try:
            conn.execute(sa.schema.CreateSchema(schema))
            config = Config(str(ROOT / "alembic.ini"))
            config.attributes.update(connection=conn, version_table_schema=schema)
            command.upgrade(config, "head")
            write_rows(conn, rows)
            methods = [
                dict(r)
                for r in conn.execute(
                    sa.select(
                        m.methods.c.id.label("method_id"), m.methods.c.activity_id
                    )
                ).mappings()
            ]
            contexts = evidence(conn, methods=methods)
            assert len(contexts) == len(methods) == 144
            assert all(c["blocks"] for c in contexts)
            assert all(not c["activity_id"].startswith("agent-") for c in contexts)
            assert {r["notice_id"] for r in rows["activities"].values()} == {
                s["id"] for s in sources
            }
            table_ids = {
                r["id"]
                for r in rows["original_blocks"].values()
                if r["kind"] == "table" and r["text"]
            }
            assert any(b["id"] in table_ids for c in contexts for b in c["blocks"])
        finally:
            transaction.rollback()


def test_three_quota_failures_stop_and_resume_without_losing_history(tmp_path):
    contexts = {"s": [{**context(), "method_id": str(i)} for i in range(3)]}
    model = FakeChat(outputs=[ModelError(429)] * 9, calls=[])
    service = OrganizationService(contexts, generator(model), tmp_path, NOW)
    assert service.organize("s") is None
    assert service.recovery.stopped
    assert (tmp_path / "quota-stops.jsonl").exists()
    resumed_model = FakeChat(outputs=[output()] * 3, calls=[])
    resumed = OrganizationService(contexts, generator(resumed_model), tmp_path, NOW)
    assert resumed.organize("s")["state"] == "complete"
    assert len(resumed_model.calls) == 3
    assert (
        len((tmp_path / "attempts.jsonl").read_text(encoding="utf-8").splitlines()) == 6
    )


@pytest.mark.parametrize(
    "kind,text,structure,expected",
    [
        ("text", "", {"images": ["https://official/image"]}, "image"),
        ("text", "Official caption", {"images": ["https://official/image"]}, "text"),
        ("table", "Reward | 10", {"images": ["https://official/image"]}, "table"),
    ],
)
def test_image_positions_are_explicit_without_sending_image_contents(
    kind, text, structure, expected
):
    from app.organization_eval import annotate_images

    block = {"id": "b", "text": text, "kind": kind}
    annotate_images(block, structure)
    assert block == {"id": "b", "text": text, "kind": expected, "image_positions": [1]}
    assert "https://" not in str(block)
