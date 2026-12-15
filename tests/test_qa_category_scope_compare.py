"""Issue 55 comparison gates use the registered baseline and no token limit."""

from copy import deepcopy

import pytest

from app.reward_class_cli import write
from maintenance import qa_category_scope_compare as compare


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_offline_fingerprint_allows_only_worker_rollout(tmp_path, monkeypatch, newline):
    monkeypatch.setattr(compare, "ROOT", tmp_path)
    worker = tmp_path / "app/qa_worker.py"
    worker.parent.mkdir()
    original = f"                        category_lists=True,{newline}".encode()
    worker.write_bytes(original)
    implementation = {"app/qa_worker.py": compare.sha(worker)}
    compare.validate_offline_implementation(implementation)
    rollout = original + f"                        qa_v3=True,{newline}".encode()
    worker.write_bytes(rollout)
    compare.validate_offline_implementation(implementation)
    worker.write_bytes(rollout + b"# unrelated change\n")
    with pytest.raises(ValueError, match="Offline implementation changed"):
        compare.validate_offline_implementation(implementation)
    other = tmp_path / "app/player_qa.py"
    other.write_bytes(original)
    implementation = {"app/player_qa.py": compare.sha(other)}
    other.write_bytes(rollout)
    with pytest.raises(ValueError, match="Offline implementation changed"):
        compare.validate_offline_implementation(implementation)


def result(identity, mode, **metrics):
    return {
        "id": identity,
        "mode": mode,
        "include_all": identity.endswith("-all"),
        "error": None,
        "metrics": {**dict.fromkeys(compare.FIELDS, 0), **metrics},
    }


def test_gates_compare_each_scope_and_do_not_limit_tokens(tmp_path):
    baseline = [
        result(f"category-01-{scope}", "new", omitted_methods=3, input_tokens=10)
        for scope in ("active", "all")
    ]
    write(tmp_path / "comparison-baseline.json", baseline)
    rows = [
        result(f"category-01-{scope}", "v3", omitted_methods=3, input_tokens=100)
        for scope in ("active", "all")
    ] + [
        result(f"condition-01-{scope}", mode, refused=mode == "v2")
        for scope in ("active", "all")
        for mode in ("v2", "v3")
    ]
    summary = compare.summarize(tmp_path, rows, True, True, False)
    assert summary["automatic_passed"]
    assert summary["passed"] is None
    assert summary["human_review"] == "pending Claude"
    for field in ("omitted_methods", "invalid_fact_count", "invalid_block_id_count"):
        failed = deepcopy(rows)
        failed[0]["metrics"][field] += 1
        assert not compare.summarize(tmp_path, failed, True, True, False)[
            "automatic_passed"
        ]
    failed = deepcopy(rows)
    failed[-1]["metrics"]["refused"] = True
    assert not compare.summarize(tmp_path, failed, True, True, False)[
        "automatic_passed"
    ]
    assert (
        compare.summarize(tmp_path, rows, False, True, False)["automatic_passed"]
        is None
    )
    assert compare.summarize(tmp_path, rows, True, True, True)["gates"] is None
    assert not compare.summarize(tmp_path, rows, True, False, False)["automatic_passed"]
