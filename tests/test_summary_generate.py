"""Checkpoint and service recovery contracts with fake models only."""

import json

import pytest
from test_player_qa import FakeChat, generator
from test_summary_content import context

from app.qa_models import ModelError
from app.summary_generate import SummaryRun, run_identity


def inputs(count=1):
    return [
        {
            **context([{"id": "b", "text": "每帳號每週領取測試幣十枚"}]),
            "method_id": f"m{i}",
            "notice_id": "n",
            "activity_id": "a",
            "rule_version": "v2",
            "split_hash": "split",
        }
        for i in range(count)
    ]


def output():
    return {
        "facts": [{"kind": "reward", "text": "測試幣", "block_ids": ["b"]}],
        "missing_information": "",
    }


def service(path, contexts, resume=False):
    return SummaryRun(
        path,
        run_identity(contexts, [["fake", "fake-0"]], 0),
        resume=resume,
        prompt_reason="Initial issue37 specification; no December2 tuning",
    )


def test_success_and_no_text_resume_without_any_new_call(tmp_path):
    contexts = inputs(2)
    contexts[1]["blocks"] = [{"id": "pic", "text": "", "kind": "image"}]
    model = FakeChat(outputs=[output()], calls=[])
    assert (
        service(tmp_path, contexts).generate(contexts, generator(model)) == "complete"
    )
    assert (
        service(tmp_path, contexts, True).generate(contexts, generator(model))
        == "complete"
    )
    assert len(model.calls) == 1
    rows = [
        json.loads(line)
        for line in (tmp_path / "methods.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
    ]
    assert [r["status"] for r in rows] == ["generated", "no_text"]


@pytest.mark.parametrize("last", [output(), {"bad": "still malformed"}])
def test_parse_failure_gets_one_extra_call_and_is_preserved(tmp_path, last):
    contexts = inputs()
    model = FakeChat(outputs=[{"bad": "malformed"}, last], calls=[])
    run = service(tmp_path, contexts)
    assert run.generate(contexts, generator(model)) == "complete"
    assert len(model.calls) == 2
    assert run.rows[0]["status"] == "failed" and not run.rows[0]["terminal"]
    assert run.rows[1]["terminal"]
    assert (
        service(tmp_path, contexts, True).generate(contexts, generator(model))
        == "complete"
    )
    assert len(model.calls) == 2


def test_402_immediately_stops_no_retry_no_fallback_and_resume(tmp_path):
    contexts = inputs(2)
    primary = FakeChat(outputs=[ModelError(402), output(), output()], calls=[])
    backup = FakeChat(outputs=[], calls=[])
    assert (
        service(tmp_path, contexts).generate(contexts, generator(primary, backup))
        == "quota_stopped"
    )
    assert len(primary.calls) == 1 and not backup.calls
    before = (tmp_path / "quota-stops.jsonl").read_bytes()
    assert not (tmp_path / "methods.jsonl").exists()
    assert (
        service(tmp_path, contexts, True).generate(contexts, generator(primary, backup))
        == "complete"
    )
    assert (tmp_path / "quota-stops.jsonl").read_bytes() == before
    assert len(primary.calls) == 3


def test_429_three_exhausted_calls_stop_entire_run(tmp_path):
    contexts = inputs(2)
    model = FakeChat(outputs=[ModelError(429) for _ in range(9)], calls=[])
    run = service(tmp_path, contexts)
    assert run.generate(contexts, generator(model)) == "quota_stopped"
    assert len(model.calls) == 9
    assert all(r["method_id"] == "m0" for r in run.rows)
    assert (
        len((tmp_path / "quota-stops.jsonl").read_text(encoding="utf-8").splitlines())
        == 1
    )


def test_429_stopped_calls_do_not_consume_recovery_rounds_on_resume(tmp_path):
    contexts = inputs()
    model = FakeChat(outputs=[ModelError(429)] * 9, calls=[])
    assert (
        service(tmp_path, contexts).generate(contexts, generator(model))
        == "quota_stopped"
    )
    resumed_model = FakeChat(outputs=[ModelError(503)] * 3 + [output()], calls=[])
    assert (
        service(tmp_path, contexts, True).generate(contexts, generator(resumed_model))
        == "complete"
    )
    assert len(resumed_model.calls) == 4


def test_unrelated_snapshot_reidentification_keeps_text_identity():
    from app.summary_content import prepare_input

    contexts = inputs()
    first = prepare_input(contexts[0])["input_hash"]
    contexts[0]["blocks"][0]["id"] = "B99"
    assert prepare_input(contexts[0])["input_hash"] == first


def test_bare_top_period_and_bracketed_method_heading_are_not_content():
    from app.summary_content import prepare_input

    value = inputs()[0]
    value["method_name"] = "圖片方法"
    value["blocks"] = [
        {"id": "date", "text": "2026/01/01 09:00 ~ 2026/02/01 23:59"},
        {"id": "heading", "text": "【圖片方法】"},
        {"id": "image", "text": "", "images": ["pic"]},
    ]
    assert prepare_input(value)["no_text"]


def test_service_recovery_and_fallback_are_reused(tmp_path):
    contexts = inputs()
    model = FakeChat(outputs=[ModelError(503)] * 3, calls=[])
    backup = FakeChat(outputs=[output()], calls=[])
    run = service(tmp_path, contexts)
    assert run.generate(contexts, generator(model, backup)) == "complete"
    assert len(model.calls) == 3 and len(backup.calls) == 1
    assert run.rows[0]["trace"]["generation_attempts"][-1]["fallback"]


def test_changed_input_or_prompt_identity_refuses_resume_before_call(tmp_path):
    contexts = inputs()
    service(tmp_path, contexts)
    contexts[0]["blocks"][0]["text"] = "不同原文"
    with pytest.raises(ValueError, match="identical"):
        service(tmp_path, contexts, True)


def test_existing_summary_skips_model_and_checkpoint(tmp_path):
    contexts = inputs()
    contexts[0]["has_summary"] = True
    model = FakeChat(outputs=[], calls=[])
    assert (
        service(tmp_path, contexts).generate(contexts, generator(model)) == "complete"
    )
    assert not model.calls and not (tmp_path / "methods.jsonl").exists()


def test_parse_retry_budget_survives_process_interruption(tmp_path, monkeypatch):
    from app import summary_generate

    contexts = inputs()
    model = FakeChat(outputs=[{"bad": 1}, output()], calls=[])
    original = summary_generate.append

    def interrupt(path, row):
        original(path, row)
        if path.name == "methods.jsonl":
            raise KeyboardInterrupt()

    run = service(tmp_path, contexts)
    monkeypatch.setattr(summary_generate, "append", interrupt)
    with pytest.raises(KeyboardInterrupt):
        run.generate(contexts, generator(model))
    monkeypatch.setattr(summary_generate, "append", original)
    assert (
        service(tmp_path, contexts, True).generate(contexts, generator(model))
        == "complete"
    )
    assert len(model.calls) == 2


def test_402_with_output_is_not_a_quota_stop(tmp_path):
    from app.player_qa import GenerationFailed

    class ReceivedOutput:
        def generate(self, *args, **kwargs):
            raise GenerationFailed(
                [{"http_status": 402, "output_received": True, "success": False}]
            )

    contexts = inputs()
    run = service(tmp_path, contexts)
    assert run.generate(contexts, ReceivedOutput()) == "complete"
    assert len(run.rows) == 2
    assert run.rows[-1]["terminal"]
    assert not (tmp_path / "quota-stops.jsonl").exists()


def test_trial_is_reproducible_outside_org_v1_and_has_required_coverage(
    private_trial_inputs,
):
    from app.organization_eval import frozen_sources
    from app.summary_content import prepare_input
    from app.summary_trial import choose_trial, trial_pool

    pool = trial_pool()
    selected, coverage = choose_trial(pool)
    assert len(selected) == 10
    assert choose_trial(list(reversed(pool))) == (selected, coverage)
    excluded = {s["id"] for s in frozen_sources()[1]}
    assert not excluded & {c["notice_id"] for c in selected}
    assert set(coverage) == {"image_only", "table", "limits", "payment"}
    assert any(
        prepare_input(c)["no_text"] and prepare_input(c)["has_images"] for c in selected
    )


def test_second_trial_retains_ten_and_adds_exact_four_issue08_methods(
    private_trial_inputs,
):
    from app.summary_trial import choose_trial, trial_pool

    pool = trial_pool()
    first, _ = choose_trial(pool)
    second, coverage = choose_trial(pool, revision=2)
    assert second[:10] == first
    assert len(second) == len({c["method_id"] for c in second}) == 14
    assert [c["method_name"] for c in second[10:]] == [
        "消除壓力！",
        "搖滾音樂節幸運箱",
        "學分",
        "露希妲之夢",
    ]
    assert coverage["revision"] == 2
    assert choose_trial(list(reversed(pool)), revision=2) == (second, coverage)


def test_third_trial_runs_only_the_three_approved_methods(private_trial_inputs):
    from app.summary_trial import choose_trial, trial_pool

    selected, coverage = choose_trial(trial_pool(), revision=3)
    assert [c["method_name"] for c in selected] == [
        "夢境禮物",
        "設計師優惠",
        "慶典裝飾技能",
    ]
    assert len({c["method_id"] for c in selected}) == 3
    assert coverage == {"revision": 3}


@pytest.mark.parametrize(
    "reason", ["Initial specification", "Revision 2: clarify weekly reward limits"]
)
def test_each_prompt_run_records_its_explicit_reason(tmp_path, reason):
    contexts = inputs()
    identity = run_identity(contexts, [["fake", "fake-0"]], 0)
    SummaryRun(tmp_path, identity, prompt_reason=reason)
    original = (tmp_path / "prompt-history.jsonl").read_bytes()
    history = json.loads(original)
    assert history["reason"] == reason
    assert history["prompt_hash"] == identity["prompt_hash"]
    SummaryRun(tmp_path, identity, resume=True)
    assert (tmp_path / "prompt-history.jsonl").read_bytes() == original


@pytest.mark.parametrize("reason", [None, "", "   "])
def test_new_run_without_prompt_reason_fails_before_any_call(tmp_path, reason):
    with pytest.raises(ValueError, match="explicit prompt reason"):
        SummaryRun(tmp_path, run_identity(inputs(), [], 0), prompt_reason=reason)
    assert not (tmp_path / "identity.json").exists()
