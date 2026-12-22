"""Paid comparison metrics, payload checks, recovery and checkpoint safety."""

from types import SimpleNamespace

import pytest
from langchain_core.messages import HumanMessage, SystemMessage

from app.player_qa import Answer, Fact
from app.reward_class_cli import write
from eval.qa_recovery import Recovery
from maintenance import qa_category_compare as compare


def case():
    return {
        "id": "category-01-all",
        "question": "椅子",
        "include_all": True,
        "new": {
            "contexts": [
                {
                    "activity_id": "a",
                    "method_id": "m1",
                    "reward_list": [1],
                    "table_rows": [],
                },
                {
                    "activity_id": "a",
                    "method_id": "m2",
                    "reward_list": [],
                    "table_rows": [1],
                },
                {
                    "activity_id": "a",
                    "method_id": "m3",
                    "reward_list": [],
                    "table_rows": [],
                },
            ]
        },
        "full_contexts": [{"blocks": [{"id": "b", "text": "椅子 | 1"}]}],
    }


def test_omissions_include_fallback_methods_and_only_valid_fact_citations():
    response = {
        "citations": [{"activity_id": "a", "method_id": "m2"}],
        "trace": {"invalid_fact_count": 2, "invalid_block_ids": ["bad", "bad"]},
        "incomplete": True,
        "refused": False,
    }
    result = compare.metrics(case(), response, 123)
    assert result["eligible_methods"] == 2
    assert result["omitted_method_ids"] == [("a", "m1")]
    assert result["invalid_fact_count"] == result["invalid_block_id_count"] == 2
    assert result["input_tokens"] == 123


def test_all_generated_facts_have_originals_in_review_including_filtered_facts():
    raw = {
        "facts": [
            {"text": "椅子", "block_ids": ["b"]},
            {"text": "錯誤", "block_ids": ["unknown"]},
        ]
    }
    rows = compare.review_facts(case(), raw, {"facts": [raw["facts"][0]]})
    assert rows[0]["accepted"]
    assert rows[0]["sources"][0]["original"]["text"] == "椅子 | 1"
    assert not rows[1]["accepted"]
    assert rows[1]["sources"][0]["original"] is None


def test_review_acceptance_ignores_annotations_but_requires_exact_fact():
    fact = {"text": "椅子", "block_ids": ["b"], "answer_terms": ["wrong"]}
    response = {"facts": [{**fact, "answer_terms": []}]}
    raw = {"facts": [fact, {**fact, "text": "changed"}, {**fact, "block_ids": []}]}
    rows = compare.review_facts(case(), raw, response)
    assert [row["accepted"] for row in rows] == [True, False, False]
    assert rows[0]["answer_terms"] == ["wrong"]


def test_payload_mismatch_stops_before_model_call():
    class NeverCalled:
        def generate(self, messages):
            pytest.fail("Paid call must not run")

    checked = compare.CheckedGenerator(NeverCalled(), "expected")
    with pytest.raises(ValueError, match="human JSON"):
        checked.generate([SystemMessage("prompt"), HumanMessage("changed")])


def test_completed_checkpoint_skips_generation_and_unfinished_intent_blocks(tmp_path):
    path = tmp_path / "requests/category-01-all-new-0.json"
    write(path, {"saved": True})
    assert compare.run_one(None, tmp_path, case(), "new", 0, {}, None) == {
        "saved": True
    }
    write(tmp_path / "requests/category-01-all-old-0.started.json", {})
    with pytest.raises(ValueError, match="Unfinished paid request"):
        compare.run_one(None, tmp_path, case(), "old", 0, {}, None)


def test_recovery_never_repeats_refusal_invalid_or_malformed_outputs(tmp_path):
    recovery = Recovery(tmp_path, [])
    for error, response in [
        (None, {"refused": True}),
        (None, {"trace": {"invalid_fact_count": 1}}),
        (
            {"code": "GENERATION_FAILED"},
            {
                "trace": {
                    "generation_attempts": [
                        {"output_received": True, "success": False, "http_status": 503}
                    ]
                }
            },
        ),
    ]:
        assert not recovery.eligible({"error": error, "response": response})
    row = {
        "error": {"code": "GENERATION_FAILED"},
        "response": {
            "trace": {
                "generation_attempts": [
                    {"output_received": False, "success": False, "http_status": 503}
                ]
            }
        },
    }
    assert recovery.eligible(row)
    assert not recovery.eligible({**row, "recovery_round": 2})


def test_summary_gates_keep_scope_separate_and_human_review_pending(tmp_path):
    rows = []
    for scope in (False, True):
        for mode in ("old", "new"):
            rows.append(
                {
                    "id": "test",
                    "mode": mode,
                    "question": "椅子",
                    "error": None,
                    "review": [],
                    "include_all": scope,
                    "metrics": {
                        "omitted_methods": 3 if mode == "old" else 2,
                        "invalid_fact_count": 0,
                        "invalid_block_id_count": 0,
                        "incomplete": True,
                        "refused": False,
                        "input_tokens": 100 if mode == "old" else 80,
                    },
                }
            )
    summary = compare.summarize(tmp_path, rows, False, True)
    assert summary["passed"] is None
    assert not summary["complete"]
    assert all(
        value is None for group in summary["gates"].values() for value in group.values()
    )
    assert summary["automatic_passed"] is None
    summary = compare.summarize(tmp_path, rows, True, True)
    assert all(
        gate["omissions"]
        and gate["input_tokens"]
        and gate["misclassified_items"] is None
        for gate in summary["gates"].values()
    )


@pytest.mark.parametrize("mode", ["old", "new", "v2", "v3"])
def test_run_one_records_success_tokens_from_database_and_replays_exact_payload(
    tmp_path, monkeypatch, mode
):
    attempts = []

    class Calls:
        def __init__(self, *args, **kwargs):
            self.number = 0

        def __call__(self, attempt):
            self.number += 1
            attempts.append(attempt)

    class FakeGenerator:
        def __init__(self, callback):
            self.callback = callback

        def generate(self, messages):
            self.callback({"success": True})
            return Answer(
                facts=[Fact(text="椅子", block_ids=["b"])],
                incomplete=False,
                refused=False,
                reason="",
            ), {}

    class FakeQA:
        def __init__(self, engine, retriever, generator, now, **kwargs):
            self.generator = generator
            assert kwargs["category_lists"] == (mode != "old")
            assert kwargs["qa_v3"] == (mode == "v3")

        def answer(self, question):
            self.generator.generate(
                [
                    SystemMessage("prompt"),
                    HumanMessage(
                        compare.human_json(
                            [] if mode == "old" else value["new"]["contexts"],
                            question,
                            now,
                            category_scope="範圍" if mode == "v3" else None,
                        )
                    ),
                ]
            )
            return {
                "facts": [{"text": "椅子", "block_ids": ["b"]}],
                "citations": [{"activity_id": "a", "method_id": "m1"}],
            }

    now = compare.datetime.fromisoformat("2026-12-14T08:26:26+00:00")
    value = {**case(), "old_contexts": [], "retrieval": {}}
    value["new"]["category_scope"] = "範圍"
    monkeypatch.setattr(compare, "QuestionCalls", Calls)
    monkeypatch.setattr(
        compare, "question_generator", lambda source, callback: FakeGenerator(callback)
    )
    monkeypatch.setattr(compare, "PlayerQA", FakeQA)
    monkeypatch.setattr(
        compare, "call_rows", lambda *args: [{"success": True, "input_tokens": 321}]
    )
    source = SimpleNamespace(secret=lambda: "secret")
    db = SimpleNamespace(engine=SimpleNamespace(begin=None))
    stopped = tmp_path / "requests/category-01-all-old-0.json"
    write(stopped, {"stopped": True})
    result = compare.run_one(
        db,
        tmp_path,
        value,
        mode,
        0,
        {"run_id": "test", "state": {"now": now.isoformat()}},
        source,
        quota_epoch=1,
    )
    assert len(attempts) == 1
    assert result["metrics"]["input_tokens"] == 321
    assert result["metrics"]["omitted_methods"] == 1
    assert result["review"][0]["accepted"]
    assert compare.read(stopped) == {"stopped": True}
    assert (tmp_path / f"requests/category-01-all-{mode}-0-quota-1.json").exists()


def test_three_quota_failures_restore_originals_without_consuming_rounds(tmp_path):
    details = [
        {"id": "success", "mode": "old", "response": {"facts": [1]}, "error": None}
    ]
    recovery = Recovery(tmp_path, details)
    for i in range(3):
        recovery.accept(
            {
                "id": str(i),
                "mode": "new",
                "recovery_round": 0,
                "error": {"code": "GENERATION_FAILED"},
                "response": {
                    "trace": {
                        "generation_attempts": [
                            {
                                "success": False,
                                "output_received": False,
                                "http_status": 429,
                                "provider": "gemini",
                                "configured_model": "flash",
                                "fallback": False,
                            }
                        ]
                    }
                },
            }
        )
    assert recovery.stopped
    assert len(details) == 1 and details[0]["id"] == "success"
    restarted = Recovery(tmp_path, compare.read_rows(tmp_path / "details.jsonl"))
    assert restarted.previous(("0", "new")) is None
    assert len(compare.read_rows(tmp_path / "quota-stops.jsonl")) == 1
