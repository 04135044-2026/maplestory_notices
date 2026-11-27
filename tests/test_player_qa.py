"""Offline structured QA, official evidence, retries and pipeline contracts."""

import hashlib
import json
from contextlib import nullcontext
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from langchain_core.documents import Document
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from test_node_import import frozen_backup as frozen_backup
from test_node_import import imported as imported
from test_node_import import imported_store as imported_store

from app import models as m
from app.config import ROOT
from app.player_qa import GenerationFailed, Generator, PlayerQA, RateLimiter
from app.qa_evidence import evidence
from app.qa_models import CodexChatModel, ModelError
from app.retrieval_adapter import create_adapter
from eval.scoring import score_pipeline, summarize


class FakeChat(CodexChatModel):
    outputs: list
    calls: list

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        self.calls.append((messages, kwargs))
        output = self.outputs.pop(0)
        if isinstance(output, Exception):
            raise output
        from langchain_core.outputs import ChatGeneration, ChatResult

        return ChatResult(
            generations=[
                ChatGeneration(
                    message=AIMessage(
                        content=json.dumps(output),
                        response_metadata={"model_name": "fake-version"},
                    )
                )
            ]
        )


def answer(blocks=None, **kwargs):
    return {
        "facts": [{"text": "fact", "block_ids": blocks}] if blocks is not None else [],
        "incomplete": blocks is None,
        "refused": blocks is None,
        "reason": "reason",
        **kwargs,
    }


def generator(*models):
    return Generator(
        [("fake", f"fake-{i}", model) for i, model in enumerate(models)],
        limiter=RateLimiter(0, sleep=lambda _: None),
        sleep=lambda _: None,
    )


def context():
    return [
        {
            "activity_id": "a",
            "method_id": "m",
            "activity_name": "title",
            "method_name": "method",
            "blocks": [{"id": "b", "source_id": "B1", "text": "official"}],
        }
    ]


def service(model, contexts=None):
    values = context() if contexts is None else contexts
    retriever = SimpleNamespace(
        invoke=lambda question: [
            Document(
                page_content=json.dumps(values),
                metadata={"methods": [{"method_id": "m"}], "top1_distance": 0.2},
            )
        ]
    )
    return PlayerQA(
        None, retriever, generator(model), datetime(2026, 10, 22, tzinfo=UTC)
    )


def test_structured_fact_uses_canonical_source_and_fixed_now():
    model = FakeChat(outputs=[answer(["b"])], calls=[])
    response = service(model).answer("question")
    assert response["citations"] == [
        {"activity_id": "a", "method_id": "m", "source_id": "B1", "block_id": "b"}
    ]
    assert response["trace"]["actual_model"] == "fake-version"
    messages, kwargs = model.calls[0]
    assert isinstance(messages[0], SystemMessage) and isinstance(
        messages[1], HumanMessage
    )
    assert "2026-10-22T00:00:00+00:00" in messages[1].content
    assert kwargs["schema"]["additionalProperties"] is False


def test_invalid_citations_are_recorded_without_guessing_and_facts_removed():
    model = FakeChat(outputs=[answer(["made-up"])], calls=[])
    response = service(model).answer("question")
    assert response["trace"]["invalid_block_ids"] == ["made-up"]
    assert response["citations"] == []
    assert response["trace"]["model_citations"][0]["source_id"] is None
    assert response["facts"] == [] and response["refused"] and response["incomplete"]


def test_refused_answer_has_no_public_citations_but_preserves_model_citations():
    result = service(FakeChat(outputs=[answer(["b"], refused=True)], calls=[])).answer(
        "q"
    )
    assert result["facts"] == result["citations"] == []
    assert result["trace"]["model_citations"] == [
        {"activity_id": "a", "method_id": "m", "source_id": "B1", "block_id": "b"}
    ]


def test_discarded_fact_does_not_contribute_valid_or_invalid_citations():
    output = answer(["b"])
    output["facts"].append({"text": "discarded", "block_ids": ["other", "invalid"]})
    contexts = context()
    contexts[0]["blocks"].append({"id": "other", "source_id": "B2", "text": "official"})
    result = service(FakeChat(outputs=[output], calls=[]), contexts).answer("q")
    assert [c["block_id"] for c in result["citations"]] == ["b"]
    assert {c["block_id"] for c in result["trace"]["model_citations"]} == {
        "b",
        "other",
        "invalid",
    }
    assert len(result["facts"]) == 1 and not result["refused"]


@pytest.mark.parametrize("output", [answer(), answer(["b"], incomplete=True)])
def test_refusal_and_partial_information(output):
    model = FakeChat(outputs=[output], calls=[])
    result = service(model).answer("question")
    assert result["incomplete"]
    assert result["refused"] == output["refused"]


def test_agent_without_official_blocks_cannot_cite_fallback():
    model = FakeChat(outputs=[answer(["agent-source"])], calls=[])
    result = service(
        model, [{"activity_id": "agent-a", "method_id": "agent-m", "blocks": []}]
    ).answer("question")
    assert result["refused"] and result["trace"]["provided_block_ids"] == []
    assert "existing agent source" not in model.calls[0][0][1].content


def test_backoff_then_fallback_and_actual_attempts():
    first = FakeChat(
        outputs=[ModelError(429), ModelError(503), ModelError(503)], calls=[]
    )
    second = FakeChat(outputs=[answer(["b"])], calls=[])
    sleeps = []
    gen = generator(first, second)
    gen.sleep = sleeps.append
    _, trace = gen.generate([HumanMessage("question")])
    attempts = trace["generation_attempts"]
    assert sleeps == [30, 60]
    assert [a["http_status"] for a in attempts] == [429, 503, 503, None]
    assert [a["fallback"] for a in attempts] == [False, False, False, True]
    assert trace["actual_model"] == "fake-version"


def test_504_retries_then_switches_to_fallback():
    primary = FakeChat(outputs=[ModelError(504) for _ in range(3)], calls=[])
    fallback = FakeChat(outputs=[answer(["b"])], calls=[])
    gen = generator(primary, fallback)
    sleeps = []
    gen.sleep = sleeps.append
    _, trace = gen.generate([HumanMessage("q")])
    assert sleeps == [30, 60]
    assert [a["http_status"] for a in trace["generation_attempts"]] == [
        504,
        504,
        504,
        None,
    ]
    assert len(primary.calls) == 3 and len(fallback.calls) == 1


def test_server_retry_after_is_respected_and_sanitized():
    first, second = ModelError(429), ModelError(503)
    first.retry_after = 45
    second.response = SimpleNamespace(headers={"Retry-After": "90"})
    gen = generator(FakeChat(outputs=[first, second, answer()], calls=[]))
    sleeps = []
    gen.sleep = sleeps.append
    _, trace = gen.generate([HumanMessage("q")])
    assert sleeps == [45, 90]
    assert [a.get("retry_delay_seconds") for a in trace["generation_attempts"]] == [
        45,
        90,
        None,
    ]


@pytest.mark.parametrize("hint", [float("nan"), float("inf"), -5, "secret-not-a-delay"])
def test_invalid_retry_hints_use_long_exponential_backoff_without_leaking(hint):
    failure = ModelError(429)
    failure.retry_after = hint
    gen = generator(FakeChat(outputs=[failure, answer()], calls=[]))
    sleeps = []
    gen.sleep = sleeps.append
    _, trace = gen.generate([HumanMessage("q")])
    assert sleeps == [30]
    assert "secret-not-a-delay" not in json.dumps(trace)


def test_wrapped_retry_hint_is_bounded():
    failure = ModelError(504)
    failure.retry_delay = "900s"
    wrapped = RuntimeError("wrapper")
    wrapped.__cause__ = failure
    gen = generator(FakeChat(outputs=[wrapped, answer()], calls=[]))
    sleeps = []
    gen.sleep = sleeps.append
    gen.generate([HumanMessage("q")])
    assert sleeps == [120]


def test_wrapped_status_retries_and_recovers_without_fallback():
    wrapped = RuntimeError("provider wrapper")
    wrapped.__cause__ = ModelError(429)
    model = FakeChat(outputs=[wrapped, answer()], calls=[])
    _, trace = generator(model).generate([HumanMessage("question")])
    assert len(trace["generation_attempts"]) == 2
    assert trace["generation_attempts"][0]["http_status"] == 429
    assert all(not a["fallback"] for a in trace["generation_attempts"])


@pytest.mark.parametrize("output", [ModelError(401), {"wrong_schema": "value"}])
def test_nontransient_and_schema_errors_do_not_switch_or_leak_messages(output):
    first = FakeChat(outputs=[output], calls=[])
    second = FakeChat(outputs=[answer()], calls=[])
    with pytest.raises(GenerationFailed) as caught:
        generator(first, second).generate([HumanMessage("question")])
    assert len(first.calls) == 1 and not second.calls
    assert len(caught.value.attempts) == 1
    assert not caught.value.attempts[0]["success"]
    assert "wrong_schema" not in str(caught.value.attempts)


def test_pipeline_scoring_deduplicates_canonical_blocks_and_never_credits_errors():
    q = {
        "answerable": True,
        "expected_method_ids": ["m"],
        "expected_activity_ids": ["a"],
        "expected_source_ids": [],
    }
    response = {
        "facts": ["f"],
        "incomplete": False,
        "refused": False,
        "citations": [
            *context()[0]["blocks"],
            {"activity_id": "a", "method_id": "m", "block_id": "b", "source_id": "B1"},
            {
                "activity_id": "a",
                "method_id": "other",
                "block_id": "b",
                "source_id": "B1",
            },
        ],
        "trace": {"methods": [{"method_id": "m"}]},
    }
    response["citations"] = response["citations"][1:]
    score = score_pipeline(q, response)
    assert score["citation_correct"] == score["citation_total"] == 1
    assert score["expected_in_top5"] and not score["false_rejection"]
    assert not score_pipeline(
        {**q, "answerable": False}, {"facts": []}, {"code": "failed"}
    )["correct_rejection"]
    summary = summarize(
        [
            {
                "id": "q",
                "level": "pipeline",
                "answerable": True,
                "score": score,
                "error": None,
            }
        ]
    )
    assert summary["pipeline"]["source_id_precision_micro"] == 1
    assert summary["pipeline"]["diagnostics"]["expected_in_top5"] == []


def test_adapter_answer_pipeline_reject_gold_and_serialize_errors(monkeypatch):
    calls = []

    def qa(question, activity_id):
        calls.append((question, activity_id))
        if question == "fail":
            raise GenerationFailed([{"http_status": 503, "success": False}])
        return {"facts": [], "incomplete": True, "refused": True}

    app = create_adapter(
        None,
        None,
        {"mode": "hybrid:e5-small:block"},
        "r",
        "block",
        qa=SimpleNamespace(answer=qa),
    )
    with TestClient(app) as client:
        assert (
            client.post(
                "/eval/answer", json={"question": "q", "activity_id": "a"}
            ).status_code
            == 200
        )
        assert client.post("/eval/pipeline", json={"question": "q"}).status_code == 200
        assert calls == [("q", "a"), ("q", None)]
        assert (
            client.post(
                "/eval/pipeline", json={"question": "q", "expected_method_ids": ["m"]}
            ).status_code
            == 422
        )
        assert (
            client.post("/eval/pipeline", json={"question": "fail"}).status_code == 502
        )


@pytest.mark.database
def test_current_method_own_and_shared_evidence_and_activity_order(imported):
    conn, *_ = imported
    candidates = (
        conn.execute(
            sa.select(m.method_blocks).where(m.method_blocks.c.role == "shared")
        )
        .mappings()
        .all()
    )
    assert candidates
    target = candidates[0]
    rows = evidence(
        conn,
        methods=[
            {"activity_id": target["activity_id"], "method_id": target["method_id"]}
        ],
    )
    assert rows and any(
        b["source_id"] == target["source_id"] for b in rows[0]["blocks"]
    )
    assert all(b["id"] and b["text"] for b in rows[0]["blocks"])
    all_blocks = evidence(conn, activity_id=target["activity_id"])
    assert len(all_blocks) == 1 and all_blocks[0]["method_id"] is None
    assert len(all_blocks[0]["blocks"]) >= len(rows[0]["blocks"])
    agent = conn.execute(
        sa.select(m.activities.c.id).where(m.activities.c.needs_reanalysis.is_(True))
    ).scalar()
    if agent:
        assert evidence(conn, activity_id=agent) == []


def test_frozen_questions_are_byte_locked():
    for name, digest in [
        (
            "questions.jsonl",
            "2882dfcc754ed3d7875f715cf26a988808f7b9026c1840b9dd3aebc4863fb84d",
        ),
        (
            "questions-traps-supplement.jsonl",
            "46acee60da72bb3dad8f1ebb5acebe59280ec8b38dffd75ccdcc758b1a4ce4cd",
        ),
        (
            "questions-traps-qa.jsonl",
            "2f496fbbbeaad8a1dcc20c1644d7e314b7260981e41f06780eba688e8e0f5c30",
        ),
    ]:
        assert hashlib.sha256((ROOT / "eval" / name).read_bytes()).hexdigest() == digest


@pytest.mark.parametrize(
    "filename,count",
    [
        ("questions.jsonl", 38),
        ("questions-traps-supplement.jsonl", 16),
        ("questions-traps-qa.jsonl", 4),
    ],
)
def test_pipeline_runner_only_sends_question_and_resumes_all_completed(
    filename, count, monkeypatch, tmp_path
):
    import importlib

    monkeypatch.syspath_prepend(str(ROOT / "eval"))
    runner = importlib.import_module("run")
    calls = []

    def request(base_url, path, payload=None):
        if path == "/eval/info":
            return {"schema_version": 1, "ollama_available": True}
        assert path == "/eval/pipeline" and set(payload) == {"question"}
        calls.append(payload)
        return {"facts": [], "incomplete": True, "refused": True}

    monkeypatch.setattr(runner, "request_json", request)
    args = SimpleNamespace(
        questions=ROOT / "eval" / filename,
        questions_sha256=None,
        level="pipeline",
        organization="skip",
        base_url="fake",
        snapshot_sha256=None,
        fixed_now=None,
        modes=["pipeline"],
        output=tmp_path,
        resume=False,
    )
    assert runner.evaluate(args) == 0
    assert len(calls) == count
    report = json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))
    assert report["complete"] and report["metrics"]["pipeline"]["questions"] == count
    args.resume = True
    calls.clear()
    assert runner.evaluate(args) == 0 and not calls


def test_provider_configuration_reads_only_dotenv_and_validates_model_ids(
    monkeypatch, tmp_path
):
    import sys

    from app import qa_models

    calls = []
    monkeypatch.setattr(qa_models, "ROOT", tmp_path)
    monkeypatch.setenv("GEMINI_API_KEY", "environment-must-not-be-used")
    monkeypatch.setitem(
        sys.modules,
        "langchain_google_genai",
        SimpleNamespace(
            ChatGoogleGenerativeAI=lambda **kwargs: calls.append(kwargs) or object()
        ),
    )
    (tmp_path / ".env").write_text(
        "GEMINI_API_KEY=dotenv-test-value\nGEMINI_MODEL=gemini-test\n"
        "GEMINI_FALLBACK_MODELS=gemini-other,gemini-test\nQA_REQUEST_INTERVAL=20\n",
        encoding="utf-8",
    )
    models, interval = qa_models.configured_models("gemini")
    assert len(models) == 2 and interval == 20
    assert all(
        c["api_key"] == "dotenv-test-value" and c["max_retries"] == 0 for c in calls
    )
    (tmp_path / ".env").write_text(
        "GEMINI_API_KEY=value\nGEMINI_MODEL=invalid-credential\n", encoding="utf-8"
    )
    with pytest.raises(ValueError, match="model IDs"):
        qa_models.configured_models("gemini")


def test_retriever_wraps_unthresholded_hybrid_and_selects_five_methods(monkeypatch):
    from app import player_qa

    calls = []

    def search(*args, **kwargs):
        calls.append(kwargs)
        return {
            "results": [{"activity_id": "a", "method_id": None}]
            + [{"activity_id": "a", "method_id": f"m{i}"} for i in range(12)],
            "top1_distance": 0.9,
            "name_hit": True,
        }

    monkeypatch.setattr(player_qa, "hybrid_search", search)
    monkeypatch.setattr(player_qa, "evidence", lambda connection, *, methods: methods)
    retriever = player_qa.MethodRetriever(
        engine=SimpleNamespace(connect=lambda: nullcontext(None)),
        embeddings=None,
        model_name="fake",
        revision="r",
        now="fixed",
    )
    result = retriever.invoke("complete question")[0]
    assert len(json.loads(result.page_content)) == 5
    assert result.metadata["top1_distance"] == 0.9
    assert calls == [{"now": "fixed", "threshold": None}]


def test_limiter_spaces_attempts_without_real_sleep():
    clock = [0.0]
    sleeps = []

    def sleep(duration):
        sleeps.append(duration)
        clock[0] += duration

    limiter = RateLimiter(15, clock=lambda: clock[0], sleep=sleep)
    limiter.wait()
    clock[0] += 3
    limiter.wait()
    limiter.wait()
    assert sleeps == [0, 12, 15]
