"""Offline answer term validation preserves the existing QA contract."""

import pytest
from test_player_qa import FakeChat, answer, context, service

from app.player_qa import PROMPT, AnnotatedAnswer


def test_prompt_examples_do_not_include_acceptance_holdouts():
    for term in (
        "點裝",
        "交換券",
        "椅子",
        "超級挑戰者",
        "90,000",
        "第1～300名",
        "燃燒衝刺班",
        "挑戰者伺服器第五季",
    ):
        assert term not in PROMPT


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
        output["fact_answer_terms"] = [terms]
    model = FakeChat(outputs=[output], calls=[])
    result = service(model, contexts).answer("q")
    assert result["facts"][0]["answer_terms"] == expected
    assert result["facts"][0]["text"] == "official <img> wrong"
    assert not result["refused"] and not result["incomplete"]
    assert len(model.calls) == 1
    assert result["citations"][0]["block_id"] == "b"


@pytest.mark.parametrize(
    "annotations, expected",
    [
        (None, [[], [], [], []]),
        ("invalid", [[], [], [], []]),
        ([["reward"]], [["reward"], [], [], []]),
        (
            [["reward"], None, [2, "step"], [], ["surplus"]],
            [["reward"], [], ["step"], []],
        ),
    ],
)
def test_separate_annotations_preserve_supporting_facts(annotations, expected):
    texts = ["reward", "condition", "step", "period"]
    facts = [{"text": text, "block_ids": [text]} for text in texts]
    contexts = context()
    contexts[0]["blocks"] = [
        {"id": text, "source_id": text, "text": text} for text in texts
    ]
    output = answer(
        facts=facts, refused=False, incomplete=False, fact_answer_terms=annotations
    )
    model = FakeChat(outputs=[output], calls=[])
    result = service(model, contexts).answer("How to obtain the reward?")
    assert result["facts"] == [
        {**fact, "answer_terms": terms}
        for fact, terms in zip(facts, expected, strict=True)
    ]
    assert result["trace"]["model_answer_terms"] == expected
    assert [citation["block_id"] for citation in result["citations"]] == texts
    assert not result["refused"] and not result["incomplete"]
    assert len(model.calls) == 1


def test_provider_schema_finishes_original_answer_before_annotations():
    schema = AnnotatedAnswer.model_json_schema()
    assert list(schema["properties"]) == [
        "facts",
        "incomplete",
        "refused",
        "reason",
        "fact_answer_terms",
    ]
    fact_schema = schema["$defs"]["ResponseFact"]
    assert list(fact_schema["properties"]) == ["text", "block_ids"]
    assert fact_schema["additionalProperties"] is False


@pytest.mark.parametrize(
    "original, text, terms",
    [
        (
            "超能力擲柶 | 9/9 9:00 ~ 9/22 23:59",
            "超能力擲柶的期間為9/9 9:00 至 9/22 23:59。",
            ["9/9 9:00", "9/22 23:59"],
        ),
        (
            "90,000 + 擊敗梅琳（困難） 挑戰者：第1～300名",
            "條件為90,000分、擊敗梅琳（困難），挑戰者第1～300名。",
            ["90,000", "第1～300名"],
        ),
        (
            "休非凱曼的帽子椅子 | 1",
            "參加任務取得休非凱曼的帽子椅子。",
            ["休非凱曼的帽子椅子"],
        ),
        (
            "12 | 終末聯盟套組交換券",
            "可取得終末聯盟套組交換券。",
            ["終末聯盟套組交換券"],
        ),
    ],
)
def test_short_condition_and_reward_terms_pass_exact_validation(original, text, terms):
    contexts = context()
    contexts[0]["blocks"][0]["text"] = original
    output = answer(["b"])
    output["facts"][0]["text"] = text
    output["fact_answer_terms"] = [terms]
    result = service(FakeChat(outputs=[output], calls=[]), contexts).answer("q")
    assert result["facts"][0]["answer_terms"] == terms
    assert result["facts"][0]["text"] == text


def test_only_cited_originals_validate_terms():
    contexts = context()
    contexts[0]["blocks"].append({"id": "c", "source_id": "B2", "text": "other"})
    output = answer(["b"])
    output["facts"][0].update(text="other")
    output["fact_answer_terms"] = [["other"]]
    assert (
        service(FakeChat(outputs=[output], calls=[]), contexts).answer("q")["facts"][0][
            "answer_terms"
        ]
        == []
    )


def test_trace_preserves_terms_for_every_model_fact_before_validation():
    output = answer(["b"])
    output["facts"][0].update(text="official wrong")
    output["facts"].append({"text": "invalid", "block_ids": ["missing"]})
    output["fact_answer_terms"] = [["official", "wrong", "official"], ["invalid"]]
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
    output = answer(["b"], facts=facts)
    if terms is not None:
        output["fact_answer_terms"] = [terms, terms]
    model = FakeChat(outputs=[output], calls=[])
    result = service(model, contexts).answer("帽子椅子要從哪些活動取得？")
    assert result["facts"] == [{**fact, "answer_terms": []} for fact in facts]
    assert [citation["block_id"] for citation in result["citations"]] == ["b", "c"]
    assert not result["refused"] and not result["incomplete"]
    assert result["trace"]["model_answer_terms"] == [terms or [], terms or []]
    assert len(model.calls) == 1
