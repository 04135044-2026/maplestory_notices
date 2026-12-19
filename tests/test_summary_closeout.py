"""Review closeout regressions independent of production data."""

from app.summary_routes import changed_lines, fact_groups


def test_changed_lines_only_show_content_edits():
    old = {"blocks": [{"text": "〔同格〕舊內容"}, {"text": "保持"}]}
    new = {"blocks": [{"text": "〔同格〕新內容"}, {"text": "保持"}]}
    assert changed_lines(old, new) == "- 舊內容\n+ 新內容"


def test_fact_groups_follow_review_order():
    facts = [
        {"kind": k, "text": k}
        for k in [
            "uncertain",
            "reward",
            "steps",
            "overview",
            "eligibility",
            "rewardQuantity",
        ]
    ]
    assert [k for k, _ in fact_groups(facts)] == [
        "overview",
        "eligibility",
        "steps",
        "reward",
        "rewardQuantity",
        "uncertain",
    ]
