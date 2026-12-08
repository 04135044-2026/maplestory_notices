"""Offline name priority, strict rejection boundary and threshold selection."""

import hashlib
import math
from contextlib import nullcontext
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from langchain_core.embeddings import Embeddings

from app import hybrid_retrieval as hybrid
from app.config import ROOT
from app.retrieval_adapter import create_adapter
from app.retrieval_thresholds import choose_threshold


def row(mid, distance=0.1, aid="a"):
    return {"activity_id": aid, "method_id": mid, "distance": distance}


class FakeEmbeddings(Embeddings):
    def __init__(self):
        self.queries = []

    def embed_query(self, text):
        self.queries.append(text)
        return [1, 0]

    def embed_documents(self, texts):
        raise AssertionError("The hybrid search must reuse stored documents")


def test_name_priority_deduplication_and_twelve_method_limit():
    names = [row("m5"), row("m2"), row("m5"), row(None, aid="activity-only")]
    vectors = [row("m" + str(i), i / 100) for i in range(20)]
    result = hybrid.merge_results(names, vectors)
    assert result["results"][0]["method_id"] is None
    assert [r["method_id"] for r in result["results"][1:4]] == ["m5", "m2", "m0"]
    assert len({r["method_id"] for r in result["results"] if r["method_id"]}) == 12
    assert len(result["results"]) == 13 and not result["not_found"]


@pytest.mark.parametrize(
    "distance,reject",
    [
        (0.1, False),
        (math.nextafter(0.1, -math.inf), False),
        (math.nextafter(0.1, math.inf), True),
    ],
)
def test_exact_threshold_boundary(distance, reject):
    assert hybrid.merge_results([], [row("m", distance)], 0.1)["not_found"] == reject


@pytest.mark.parametrize("names", [[row("name")], [row(None)]])
def test_any_name_hit_prevents_rejection_even_when_vector_is_far_or_absent(names):
    for vectors in ([row("vector", 0.9)], []):
        result = hybrid.merge_results(names, vectors, 0.01)
        assert not result["not_found"] and result["results"]


def test_empty_and_unthresholded_cases():
    assert hybrid.merge_results([], [], None)["not_found"]
    assert not hybrid.merge_results([], [row("far", 1.9)], None)["not_found"]
    with pytest.raises(ValueError):
        hybrid.merge_results([], [], math.nan)


def observation(qid, distance, *, answerable=True, hits=1, name=False):
    return {
        "id": qid,
        "answerable": answerable,
        "expected_method_ids": ["m"] if answerable else [],
        "error": None,
        "score": {"method": {"hits_at_5": hits}},
        "response": {"trace": {"top1_distance": distance, "name_hit": name}},
    }


def test_threshold_rule_keeps_five_percentage_points_and_ties_choose_largest_cut():
    # Dropping one of twenty perfect answers is exactly five percentage points.
    values = [observation(f"q{i}", 0.1 if i < 19 else 0.19) for i in range(20)]
    values += [
        observation("t1", 0.2, answerable=False),
        observation("t2", 0.3, answerable=False),
    ]
    fit = choose_threshold(values)
    assert fit["selected"]["threshold"] == 0.19
    assert fit["selected"]["trap_rejections"] == 2
    assert fit["selected"]["method_recall_at_5"] == 1
    assert all(r["admissible"] for r in fit["curve"])
    # If the harder positive is above the first trap, exactly one loss is allowed.
    values[19] = observation("q19", 0.25)
    fit = choose_threshold(values)
    assert fit["selected"]["threshold"] == 0.1
    assert fit["selected"]["method_recall_at_5"] == 0.95
    assert fit["selected"]["false_rejection_ids"] == ["q19"]


def test_unthresholded_is_widest_tie_and_name_hits_override_curve_rejection():
    fit = choose_threshold(
        [observation("q", 0.3), observation("t", 0.2, answerable=False, name=True)]
    )
    assert (
        fit["selected"]["threshold"] is None and fit["selected"]["trap_rejections"] == 0
    )
    with pytest.raises(ValueError):
        choose_threshold([observation("q", 0.1)])


def test_fractional_recalls_and_incomplete_or_duplicate_observations():
    d = observation("q", 0.3)
    d["expected_method_ids"] = ["m1", "m2", "m3"]
    fit = choose_threshold([d, observation("t", 0.2, answerable=False)])
    assert fit["selected"]["recall_fraction"] == "1/3"
    with pytest.raises(ValueError):
        choose_threshold([d, d, observation("t", 0.2, answerable=False)])
    with pytest.raises(ValueError):
        choose_threshold(
            [
                {**d, "error": {"code": "HTTP_ERROR"}},
                observation("t", 0.2, answerable=False),
            ]
        )


def test_fake_embeddings_and_adapter_contract(monkeypatch):
    names = []
    queries = []

    def search(connection, question, *, now, terms, retrieval_aliases):
        assert retrieval_aliases
        queries.append(question)
        return names

    monkeypatch.setattr(hybrid, "search_catalog", search)
    monkeypatch.setattr(hybrid, "rank", lambda *a: [row("vector", 0.2)])
    embeddings = FakeEmbeddings()
    info = {
        "mode": "vector:e5-small:method",
        "modes": ["vector:e5-small:method", "hybrid:e5-small:method"],
        "embedding_model": "fake",
        "fixed_now": "2026-10-22T04:00:00.000Z",
    }
    app = create_adapter(
        SimpleNamespace(connect=lambda: nullcontext(None)),
        embeddings,
        info,
        "r",
        "method",
        threshold=0.1,
    )
    with TestClient(app) as client:
        assert client.get("/eval/info").json()["threshold"] == 0.1
        response = client.post(
            "/eval/search",
            json={"question": " 完整問句？ ", "mode": "hybrid:e5-small:method"},
        ).json()
        assert response["not_found"] and response["results"] == []
        names.append(row("name"))
        response = client.post(
            "/eval/search",
            json={"question": " 完整問句？ ", "mode": "hybrid:e5-small:method"},
        ).json()
        assert [r["method_id"] for r in response["results"]] == ["name", "vector"]
        assert response["trace"]["name_hit"] and not response["not_found"]
        assert (
            client.post(
                "/eval/search",
                json={
                    "question": "q",
                    "mode": "hybrid:e5-small:method",
                    "expected_method_ids": [],
                },
            ).status_code
            == 422
        )
    assert queries == [" 完整問句？ "] * 2 and embeddings.queries == queries


def test_supplement_is_frozen_and_original_questions_unchanged():
    assert (
        hashlib.sha256(
            (ROOT / "eval/questions-traps-supplement.jsonl").read_bytes()
        ).hexdigest()
        == "46acee60da72bb3dad8f1ebb5acebe59280ec8b38dffd75ccdcc758b1a4ce4cd"
    )
    assert (
        hashlib.sha256((ROOT / "eval/questions.jsonl").read_bytes()).hexdigest()
        == "2882dfcc754ed3d7875f715cf26a988808f7b9026c1840b9dd3aebc4863fb84d"
    )
