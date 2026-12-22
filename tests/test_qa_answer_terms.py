"""Offline answer term validation preserves the existing QA contract."""

import pytest
from test_player_qa import FakeChat, answer, context, service


@pytest.mark.parametrize(
    "terms, expected",
    [
        (None, []),
        ([], []),
        (["official", "wrong", "official"], ["official"]),
        (["?fficial", "off icial", " ", 2], []),
        (["<img>"], ["<img>"]),
    ],
)
def test_terms_are_optional_and_exact_without_affecting_answer(terms, expected):
    contexts = context()
    contexts[0]["blocks"][0]["text"] = "official <img>"
    output = answer(["b"])
    output["facts"][0]["text"] = "official <img> wrong"
    if terms is not None:
        output["facts"][0]["answer_terms"] = terms
    model = FakeChat(outputs=[output], calls=[])
    result = service(model, contexts).answer("q")
    assert result["facts"][0]["answer_terms"] == expected
    assert result["facts"][0]["text"] == "official <img> wrong"
    assert not result["refused"] and not result["incomplete"]
    assert len(model.calls) == 1
    assert result["citations"][0]["block_id"] == "b"


def test_only_cited_originals_validate_terms():
    contexts = context()
    contexts[0]["blocks"].append({"id": "c", "source_id": "B2", "text": "other"})
    output = answer(["b"])
    output["facts"][0].update(text="other", answer_terms=["other"])
    assert (
        service(FakeChat(outputs=[output], calls=[]), contexts).answer("q")["facts"][0][
            "answer_terms"
        ]
        == []
    )


def test_trace_preserves_terms_for_every_model_fact_before_validation():
    output = answer(["b"])
    output["facts"][0].update(
        text="official wrong", answer_terms=["official", "wrong", "official"]
    )
    output["facts"].append(
        {"text": "invalid", "block_ids": ["missing"], "answer_terms": ["invalid"]}
    )
    model = FakeChat(outputs=[output], calls=[])
    result = service(model).answer("q")
    assert result["trace"]["model_answer_terms"] == [
        ["official", "wrong", "official"],
        ["invalid"],
    ]
    assert result["facts"] == [
        {"text": "official wrong", "block_ids": ["b"], "answer_terms": ["official"]}
    ]
    assert len(model.calls) == 1


@pytest.mark.parametrize("terms", [None, [], ["星光活動"]])
def test_find_activities_keeps_all_facts_when_titles_are_only_labels(terms):
    contexts = context()
    contexts[0]["activity_name"] = "星光活動"
    contexts[0]["blocks"] = [
        {"id": "b", "source_id": "B1", "text": "完成任務可獲得帽子椅子。"},
        {"id": "c", "source_id": "B2", "text": "累積點數可兌換帽子椅子。"},
    ]
    facts = [
        {"text": "完成任務可獲得帽子椅子。", "block_ids": ["b"]},
        {"text": "累積點數可兌換帽子椅子。", "block_ids": ["c"]},
    ]
    if terms is not None:
        for fact in facts:
            fact["answer_terms"] = terms
    model = FakeChat(outputs=[answer(["b"], facts=facts)], calls=[])
    result = service(model, contexts).answer("帽子椅子要從哪些活動取得？")
    assert result["facts"] == [{**fact, "answer_terms": []} for fact in facts]
    assert [citation["block_id"] for citation in result["citations"]] == ["b", "c"]
    assert not result["refused"] and not result["incomplete"]
    assert result["trace"]["model_answer_terms"] == [terms or [], terms or []]
    assert len(model.calls) == 1
