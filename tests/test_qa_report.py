"""Compare both citation policies without changing any recorded model output."""

import copy
import importlib

import pytest

from app.config import ROOT


@pytest.fixture
def reporting(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "eval"))
    return importlib.import_module("qa_report")


def question(identity, response, **changes):
    return {
        "id": identity,
        "level": "pipeline",
        "mode": "pipeline",
        "answerable": True,
        "expected_activity_ids": ["a"],
        "expected_method_ids": ["m"],
        "expected_source_ids": [],
        "response": response,
        "error": None,
        **changes,
    }


@pytest.mark.parametrize("new_response", [False, True])
def test_both_policies_match_for_old_and_new_responses_without_mutation(
    reporting, new_response
):
    valid = {"activity_id": "a", "method_id": "m", "source_id": "B1", "block_id": "b"}
    dropped = {**valid, "source_id": "B2", "block_id": "other"}
    invalid = {
        "activity_id": None,
        "method_id": None,
        "source_id": None,
        "block_id": "invalid",
    }
    responses = [
        {
            "facts": [{"text": "kept", "block_ids": ["b"]}],
            "refused": False,
            "incomplete": True,
            "citations": [valid, dropped, invalid],
        },
        {"facts": [], "refused": True, "incomplete": True, "citations": [valid]},
    ]
    if new_response:
        for response, public in zip(responses, [[valid], []], strict=True):
            response["trace"] = {"model_citations": response["citations"]}
            response["citations"] = public
    rows = [question(f"q{i}", response) for i, response in enumerate(responses)]
    original = copy.deepcopy(rows)
    registered = reporting.summarize(reporting.citation_rows(rows, corrected=False))[
        "pipeline"
    ]
    corrected = reporting.summarize(reporting.citation_rows(rows, corrected=True))[
        "pipeline"
    ]
    assert registered["source_id_precision_micro"] == 0.75
    assert registered["source_id_precision_macro"] == pytest.approx(5 / 6)
    assert corrected["source_id_precision_micro"] == 1
    assert corrected["source_id_precision_macro"] == 0.5
    assert rows == original
    assert reporting.rejection_breakdown(rows) == {
        "full_refusal_ids": ["q1"],
        "partial_incomplete_ids": ["q0"],
    }


def test_errors_and_traps_are_not_classified_as_false_rejections(reporting):
    response = {"facts": [], "incomplete": True, "refused": True}
    rows = [
        question("error", response, error={"code": "GENERATION_FAILED"}),
        question("trap", response, answerable=False),
        question("empty", {**response, "refused": False}),
    ]
    assert reporting.rejection_breakdown(rows) == {
        "full_refusal_ids": ["empty"],
        "partial_incomplete_ids": [],
    }


def test_complete_report_has_both_scores_and_rejection_categories(reporting, tmp_path):
    import json

    citation = {
        "activity_id": "a",
        "method_id": "m",
        "source_id": "B1",
        "block_id": "b",
    }
    response = {
        "facts": [],
        "refused": True,
        "incomplete": True,
        "citations": [citation],
    }
    records = [
        question(
            f"a{i}", response, level="answer", mode="answer", expected_source_ids=["B1"]
        )
        for i in range(25)
    ]
    records += [question(f"q{i}", response) for i in range(36)]
    records += [
        question(f"{prefix}trap{i}", response, answerable=False)
        for prefix, count in [("q", 2), ("s", 16), ("h", 4)]
        for i in range(count)
    ]
    for provider in ["codex", "gemini"]:
        output = tmp_path / provider / "all"
        output.mkdir(parents=True)
        output.joinpath("details.jsonl").write_text(
            "\n".join(json.dumps(r) for r in records), encoding="utf-8"
        )
    node = tmp_path / "node.json"
    baseline = reporting.summarize(reporting.citation_rows(records, corrected=False))[
        "answer"
    ]
    node.write_text(json.dumps({"metrics": {"answer": baseline}}), encoding="utf-8")
    result = reporting.report(tmp_path, node)
    assert result["codex"]["metrics"]["answer"]["source_id_precision_micro"] == 1
    assert (
        result["codex"]["corrected_metrics"]["answer"]["source_id_precision_micro"]
        is None
    )
    assert len(result["gemini"]["rejection_breakdown"]["full_refusal_ids"]) == 36
    markdown = (tmp_path / "comparison.md").read_text(encoding="utf-8")
    assert markdown.count("Pre-registered micro / macro") == 2
    assert markdown.count("Corrected micro / macro") == 2
    assert "Full refusal | Partial + incomplete" in markdown
    assert "22/22 (full refusal 22)" in markdown
    assert result["gemini"]["full_refusals"]["pipeline"][""] == 22


def test_full_refusals_exclude_partial_answers_and_errors(reporting):
    records = [
        question("h1", {"facts": [], "refused": True}, answerable=False),
        question(
            "h2",
            {"facts": [{"block_ids": ["b"]}], "incomplete": True},
            answerable=False,
        ),
        question("h3", {}, answerable=False, error={"code": "TimeoutError"}),
        question("q1", {"facts": [], "refused": True}),
    ]
    assert reporting.full_refusals(records, "pipeline") == 1
    assert reporting.full_refusals(records, "pipeline", "h") == 1
