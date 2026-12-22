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
