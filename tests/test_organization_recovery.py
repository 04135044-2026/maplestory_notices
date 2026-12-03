"""Offline checks for the maintainer's narrowly approved 402 amendment."""

from copy import deepcopy

import pytest
from fastapi.testclient import TestClient
from test_organization import NOW, context, output
from test_player_qa import FakeChat, generator

from app import organization_recovery as recovery
from app.organization import organize_method
from app.organization_eval import OrganizationService, create_app
from app.qa_models import ModelError
from eval.qa_recovery import read_rows, replace_rows


def failure(status=402, received=False):
    return {
        "id": "m",
        "mode": "organization",
        "recovery_round": 0,
        "error": {"code": "GENERATION_FAILED"},
        "response": {
            "trace": {
                "generation_attempts": [
                    {
                        "http_status": status,
                        "output_received": received,
                        "success": False,
                    }
                ]
            }
        },
    }


@pytest.mark.parametrize(
    "status,received,expected",
    [
        (402, False, True),
        (402, True, False),
        (429, False, False),
        (503, False, False),
        (None, False, False),
    ],
)
def test_only_output_free_402_is_payment_pause(status, received, expected):
    assert recovery.payment_pause(failure(status, received)) is expected
    mixed = failure(status, received)
    mixed["response"]["trace"]["generation_attempts"].insert(
        0, {"http_status": 503, "output_received": True, "success": False}
    )
    assert not recovery.payment_pause(mixed)


def test_first_402_stops_all_methods_without_retry_or_fallback(tmp_path):
    primary = FakeChat(outputs=[ModelError(402)], calls=[])
    fallback = FakeChat(outputs=[output()], calls=[])
    contexts = {"s": [context(), {**context(), "method_id": "m2"}]}
    service = OrganizationService(contexts, generator(primary, fallback), tmp_path, NOW)
    client = TestClient(create_app(service, {}))
    result = client.post("/eval/organize", json={"source_id": "s"})
    assert result.status_code == 402
    assert result.json()["error"]["code"] == "PAYMENT_REQUIRED"
    assert len(primary.calls) == 1 and fallback.calls == []
    assert service.recovery.details == []
    stops = read_rows(tmp_path / "quota-stops.jsonl")
    assert len(stops) == 1 and stops[0]["row"]["recovery_round"] == 0
    original_bytes = (tmp_path / "quota-stops.jsonl").read_bytes()
    resumed_model = FakeChat(outputs=[output(), output()], calls=[])
    resumed = OrganizationService(contexts, generator(resumed_model), tmp_path, NOW)
    assert resumed.organize("s")["state"] == "complete"
    assert len(resumed_model.calls) == 2
    assert all(r["recovery_round"] == 0 for r in resumed.recovery.details)
    assert (tmp_path / "quota-stops.jsonl").read_bytes() == original_bytes


def test_received_output_keeps_original_scoring_rule(tmp_path):
    row = failure(received=True)
    handler = recovery.OrganizationRecovery(tmp_path, [])
    handler.accept(row)
    assert not handler.stopped and handler.details == [row]
    assert not handler.eligible(row)
    assert not (tmp_path / "quota-stops.jsonl").exists()


def test_payment_pause_does_not_spend_existing_recovery_round(tmp_path):
    model = FakeChat(outputs=[ModelError(503)] * 3, calls=[])
    failed = organize_method(generator(model), context(), NOW)
    previous = {
        "id": "m",
        "mode": "organization",
        "recovery_round": 1,
        "error": failed["error"],
        "response": failed,
    }
    replace_rows(tmp_path / "details.jsonl", [previous])
    paused = OrganizationService(
        {"s": [context()]},
        generator(FakeChat(outputs=[ModelError(402)], calls=[])),
        tmp_path,
        NOW,
    )
    assert paused.organize("s") is None
    assert paused.recovery.details == [previous]
    resumed = OrganizationService(
        {"s": [context()]},
        generator(FakeChat(outputs=[output()], calls=[])),
        tmp_path,
        NOW,
    )
    assert resumed.organize("s")["state"] == "complete"
    assert resumed.recovery.details[0]["recovery_round"] == 2


def test_original_four_rows_preserved_and_only_return_them_to_pending(tmp_path):
    good = {"id": "good", "mode": "organization", "response": {"facts": ["x"]}}
    malformed = failure(received=True)
    paused = [{**failure(), "id": str(i)} for i in range(4)]
    replace_rows(tmp_path / "details.jsonl", [good, malformed, *paused])
    assert recovery.archive_payment_rows(tmp_path) == paused
    assert read_rows(tmp_path / "details.jsonl") == [good, malformed]
    events = read_rows(tmp_path / "quota-stops.jsonl")
    assert [e["row"] for e in events] == paused
    original_bytes = (tmp_path / "quota-stops.jsonl").read_bytes()
    assert recovery.archive_payment_rows(tmp_path) == []
    assert (tmp_path / "quota-stops.jsonl").read_bytes() == original_bytes


def identities(monkeypatch):
    before = {
        "models": [["gemini", "primary"], ["gemini", "fallback"]],
        "prompt_sha256": "prompt",
        "sources": ["frozen"],
        "interval": 15,
        "implementation": {
            "app/organization_eval.py": "old",
            "eval/README.md": "old-readme",
            "app/player_qa.py": "unchanged",
        },
    }
    monkeypatch.setattr(
        recovery, "ORIGINAL_402_IDENTITY", recovery.identity_hash(before)
    )
    after = deepcopy(before)
    after["implementation"].update(
        {
            "app/organization_eval.py": "new",
            "eval/README.md": "new-readme",
            "app/organization_recovery.py": "new-module",
        }
    )
    return before, after


def test_upgrade_allows_only_the_exact_original_run_and_registered_files(monkeypatch):
    before, after = identities(monkeypatch)
    assert set(recovery.validate_402_upgrade(before, after)) == recovery.UPGRADE_FILES
    after["implementation"]["app/player_qa.py"] = "not-approved"
    with pytest.raises(ValueError, match="registered 402"):
        recovery.validate_402_upgrade(before, after)
    before["interval"] = 0
    with pytest.raises(ValueError, match="approved interrupted"):
        recovery.validate_402_upgrade(before, after)


@pytest.mark.parametrize("field", ["models", "prompt_sha256", "sources", "interval"])
def test_upgrade_rejects_prompt_input_model_or_interval_changes(monkeypatch, field):
    before, after = identities(monkeypatch)
    after[field] = "changed"
    with pytest.raises(ValueError, match="cannot change"):
        recovery.validate_402_upgrade(before, after)
