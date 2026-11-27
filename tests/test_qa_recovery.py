"""Offline recovery tests exercise the HTTP runner with fake structured models."""

import importlib
import json
from io import BytesIO
from types import SimpleNamespace
from urllib.error import HTTPError

import pytest
from test_player_qa import FakeChat, answer, generator

from app.config import ROOT
from app.player_qa import GenerationFailed
from app.qa_models import ModelError
from eval.qa_recovery import Recovery, quota_failure, service_failure


@pytest.fixture
def runner(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "eval"))
    return importlib.import_module("run")


def setup_run(tmp_path, runner, monkeypatch, outputs, fallback_outputs=None):
    questions = [
        {
            "id": f"h{i}",
            "question": f"question-{i}",
            "level": "search",
            "type": "trap",
            "answerable": False,
        }
        for i in range(4)
    ]
    path = tmp_path / "questions.jsonl"
    path.write_text("\n".join(json.dumps(q) for q in questions), encoding="utf-8")
    model = FakeChat(outputs=outputs, calls=[])
    gen = generator(model)
    if fallback_outputs is not None:
        gen = generator(model, FakeChat(outputs=fallback_outputs, calls=[]))
    requested = []

    def request(base, path, payload=None, **kwargs):
        if path == "/eval/info":
            return {
                "schema_version": 1,
                "ollama_available": True,
                "system": "python-player-qa",
            }
        requested.append(payload["question"])
        try:
            result, trace = gen.generate([])
            return {**result.model_dump(), "trace": trace}
        except GenerationFailed as exc:
            body = {
                "error": {"code": "GENERATION_FAILED"},
                "trace": {"generation_attempts": exc.attempts},
            }
            raise HTTPError(
                base, 502, "failed", {}, BytesIO(json.dumps(body).encode())
            ) from None

    monkeypatch.setattr(runner, "request_json", request)
    args = SimpleNamespace(
        questions=path,
        questions_sha256=None,
        level="pipeline",
        organization="skip",
        base_url="fake",
        snapshot_sha256=None,
        fixed_now=None,
        modes=["pipeline"],
        output=tmp_path / "run",
        resume=False,
        qa_recovery=True,
    )
    return args, requested, model


def rows(path):
    return [json.loads(s) for s in path.read_text(encoding="utf-8").splitlines() if s]


@pytest.mark.parametrize("failed_again", [False, True])
def test_evaluator_timeout_replays_once_and_keeps_original(
    tmp_path, runner, monkeypatch, failed_again
):
    args, calls, model = setup_run(
        tmp_path, runner, monkeypatch, [answer() for _ in range(4)]
    )
    assert runner.evaluate(args) == 0
    saved = rows(args.output / "details.jsonl")
    saved[0].update(
        response={},
        error={"code": "TimeoutError", "message": "timed out"},
        elapsed_seconds=4745,
    )
    original = saved[0].copy()
    from eval.qa_recovery import replace_rows

    replace_rows(args.output / "details.jsonl", saved)
    model.outputs.extend(
        [ModelError(503) for _ in range(3)] if failed_again else [answer()]
    )
    calls.clear()
    args.resume = True
    assert runner.evaluate(args) == int(failed_again)
    assert calls == ["question-0"]
    replay = next(r for r in rows(args.output / "details.jsonl") if r["id"] == "h0")
    assert replay["recovery_round"] == replay["recovery_limit"] == 1
    assert rows(args.output / "recovery-history.jsonl")[0]["previous"] == original
    assert runner.evaluate(args) == int(failed_again) and calls == ["question-0"]


def test_transport_retry_requires_no_response_and_no_generation_trace(tmp_path):
    state = Recovery(tmp_path, [])
    base = {"error": {"code": "URLError"}, "response": {}, "recovery_round": 0}
    assert state.eligible(base)
    assert not state.eligible({**base, "response": {"facts": []}})
    assert not state.eligible(
        {**base, "response": {"trace": {"generation_attempts": []}}}
    )
    assert not state.eligible({**base, "recovery_round": 1})


def test_three_quota_questions_stop_without_details_and_resume_in_order(
    tmp_path, runner, monkeypatch
):
    args, calls, model = setup_run(
        tmp_path, runner, monkeypatch, [ModelError(429) for _ in range(9)]
    )
    assert runner.evaluate(args) == 2
    assert calls == [f"question-{i}" for i in range(3)]
    assert rows(args.output / "details.jsonl") == []
    stops = rows(args.output / "quota-stops.jsonl")
    assert [r["id"] for r in stops[0]["questions"]] == ["h0", "h1", "h2"]
    assert all(r["recovery_round"] == 0 for r in stops[0]["questions"])
    model.outputs.extend([answer() for _ in range(4)])
    calls.clear()
    args.resume = True
    assert runner.evaluate(args) == 0
    assert calls == [f"question-{i}" for i in range(4)]
    assert all(r["recovery_round"] == 0 for r in rows(args.output / "details.jsonl"))


def test_primary_503_fallback_429_stops_without_consuming_recovery_rounds(
    tmp_path, runner, monkeypatch
):
    args, calls, _ = setup_run(
        tmp_path,
        runner,
        monkeypatch,
        [ModelError(503) for _ in range(9)],
        [ModelError(429) for _ in range(9)],
    )
    assert runner.evaluate(args) == 2
    assert calls == [f"question-{i}" for i in range(3)]
    assert rows(args.output / "details.jsonl") == []
    stopped = rows(args.output / "quota-stops.jsonl")[0]["questions"]
    assert all(quota_failure(row) and row["recovery_round"] == 0 for row in stopped)


def test_successful_fallback_is_not_a_quota_failure(tmp_path, runner, monkeypatch):
    args, calls, _ = setup_run(
        tmp_path,
        runner,
        monkeypatch,
        [ModelError(503) for _ in range(12)],
        [answer() for _ in range(4)],
    )
    assert runner.evaluate(args) == 0
    assert len(calls) == 4 and not (args.output / "quota-stops.jsonl").exists()
    assert not any(quota_failure(row) for row in rows(args.output / "details.jsonl"))


def test_503_retries_only_two_rounds_and_never_stops_for_quota(
    tmp_path, runner, monkeypatch
):
    args, calls, _ = setup_run(
        tmp_path, runner, monkeypatch, [ModelError(503) for _ in range(36)]
    )
    assert runner.evaluate(args) == 1
    assert len(calls) == 12
    assert all(r["recovery_round"] == 2 for r in rows(args.output / "details.jsonl"))
    assert len(rows(args.output / "recovery-history.jsonl")) == 8
    assert not (args.output / "quota-stops.jsonl").exists()
    args.resume = True
    assert runner.evaluate(args) == 1 and len(calls) == 12


def test_bad_structured_output_and_refusals_are_not_rerun(
    tmp_path, runner, monkeypatch
):
    args, calls, _ = setup_run(
        tmp_path, runner, monkeypatch, [{"wrong": True}, answer(), answer(), answer()]
    )
    assert runner.evaluate(args) == 1
    assert len(calls) == 4
    bad = rows(args.output / "details.jsonl")[0]
    assert not service_failure(bad)
    assert bad["response"]["trace"]["generation_attempts"][0]["output_received"]


def test_individual_429_then_success_is_counted_and_recovered(
    tmp_path, runner, monkeypatch
):
    args, calls, _ = setup_run(
        tmp_path,
        runner,
        monkeypatch,
        [ModelError(429) for _ in range(3)] + [answer() for _ in range(4)],
    )
    assert runner.evaluate(args) == 0
    assert calls == [
        "question-0",
        "question-1",
        "question-2",
        "question-3",
        "question-0",
    ]
    assert rows(args.output / "recovery-history.jsonl")[0]["previous"]["error"]
    assert (
        next(r for r in rows(args.output / "details.jsonl") if r["id"] == "h0")[
            "recovery_round"
        ]
        == 1
    )


def quota_row(identity):
    return {
        "id": identity,
        "mode": "pipeline",
        "error": {"code": "GENERATION_FAILED"},
        "response": {
            "trace": {"generation_attempts": [{"http_status": 429, "success": False}]}
        },
        "recovery_round": 0,
    }


def test_quota_streak_crosses_groups_and_removes_provisional_results(tmp_path):
    guard = []
    first, second = tmp_path / "first", tmp_path / "second"
    first.mkdir()
    second.mkdir()
    earlier = Recovery(first, [], guard)
    earlier.accept(quota_row("q1"))
    earlier.accept(quota_row("q2"))
    earlier.flush()
    assert len(rows(first / "details.jsonl")) == 2
    later = Recovery(second, [], guard)
    later.accept(quota_row("q3"))
    assert later.stopped
    assert rows(first / "details.jsonl") == rows(second / "details.jsonl") == []
    assert rows(first / "quota-stops.jsonl")[0] == rows(second / "quota-stops.jsonl")[0]


def test_interrupted_pending_quota_survives_resume(tmp_path):
    first = Recovery(tmp_path, [])
    first.accept(quota_row("q1"))
    first.accept(quota_row("q2"))
    resumed = Recovery(tmp_path, [])
    resumed.accept(quota_row("q3"))
    assert resumed.stopped and rows(tmp_path / "details.jsonl") == []


def test_pending_retry_takes_precedence_over_the_previous_failure(tmp_path):
    original = quota_row("q1")
    state = Recovery(tmp_path, [original])
    retried = {**original, "recovery_round": 1}
    state.accept(retried)
    assert state.previous(("q1", "pipeline")) is retried


def test_cross_group_quota_streak_survives_process_restart(tmp_path):
    first, second = tmp_path / "first", tmp_path / "second"
    first.mkdir()
    second.mkdir()
    state = Recovery(first, [])
    state.accept(quota_row("q1"))
    state.accept(quota_row("q2"))
    state.flush()
    guard = []
    Recovery(first, rows(first / "details.jsonl"), guard)
    restarted = Recovery(second, [], guard)
    restarted.accept(quota_row("q3"))
    assert restarted.stopped and rows(first / "details.jsonl") == []
    assert rows(first / "quota-tail.jsonl") == []


def test_quota_stop_rolls_back_to_the_first_round_without_duplicate_ids(tmp_path):
    first, second = quota_row("q1"), quota_row("q2")
    state = Recovery(tmp_path, [first, second])
    state.accept({**first, "recovery_round": 1})
    state.flush()
    state.accept({**second, "recovery_round": 1})
    state.flush()
    state.accept({**first, "recovery_round": 2})
    assert state.stopped
    assert rows(tmp_path / "details.jsonl") == [first, second]


@pytest.mark.parametrize(
    "status,kind,received,expected",
    [
        (504, "GoogleAPIError", False, True),
        (None, "ConnectionError", False, True),
        (503, "ValueError", True, False),
        (401, "ModelError", False, False),
    ],
)
def test_recovery_uses_only_sanitized_failure_trace(status, kind, received, expected):
    row = quota_row("anything")
    row["response"]["trace"]["generation_attempts"] = [
        {"http_status": status, "error_type": kind, "output_received": received}
    ]
    assert service_failure(row) is expected
