"""Thin, search-only HTTP evaluation transport; never receives gold answers."""

import time
from datetime import datetime

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from app.hybrid_retrieval import hybrid_search
from app.retrieval import rank
from app.search import search_catalog


class SearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str = Field(max_length=500)
    mode: str


class AnswerRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str = Field(max_length=500)
    activity_id: str


class PipelineRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str = Field(max_length=500)


def create_adapter(
    engine, embeddings, info, model_revision, composition, *, threshold=None, qa=None
):
    info = dict(info)
    if any(mode.startswith("hybrid:") for mode in info.get("modes", [info["mode"]])):
        info["threshold"] = threshold
    app = FastAPI()

    @app.get("/eval/info")
    def metadata():
        return info

    @app.post("/eval/search")
    def search(request: SearchRequest):
        started = time.perf_counter()
        modes = set(info.get("modes", [info["mode"]])) | {"keyword"}
        if request.mode not in modes:
            return JSONResponse(
                {"error": {"code": "UNSUPPORTED_MODE"}}, status_code=400
            )
        with engine.connect() as connection:
            if request.mode.startswith("hybrid:"):
                merged = hybrid_search(
                    connection,
                    request.question,
                    embeddings,
                    info["embedding_model"],
                    model_revision,
                    composition,
                    now=datetime.fromisoformat(
                        info["fixed_now"].replace("Z", "+00:00")
                    ),
                    threshold=threshold,
                )
                return {
                    "results": merged["results"],
                    "not_found": merged["not_found"],
                    "retrieval_path": request.mode,
                    "trace": {
                        "ranking": merged["ranking"],
                        "name_hit": merged["name_hit"],
                        "name_results": merged["name_results"],
                        "top1_distance": merged["top1_distance"],
                        "threshold": threshold,
                        "duration_seconds": time.perf_counter() - started,
                        "generation_attempts": [],
                    },
                }
            if request.mode == "keyword":
                results = search_catalog(
                    connection,
                    request.question,
                    now=datetime.fromisoformat(
                        info["fixed_now"].replace("Z", "+00:00")
                    ),
                )
                rows = [
                    {k: r[k] for k in ("activity_id", "method_id")} for r in results
                ]
            else:
                query = embeddings.embed_query(request.question)
                rows = rank(
                    connection,
                    query,
                    info["embedding_model"],
                    model_revision,
                    composition,
                )
        return {
            "results": rows[:12] if request.mode != "keyword" else rows,
            "not_found": not rows,
            "retrieval_path": request.mode,
            "trace": {
                "ranking": rows,
                "duration_seconds": time.perf_counter() - started,
                "generation_attempts": [],
            },
        }

    def generate(request, activity_id=None):
        if qa is None:
            return JSONResponse(
                {"error": {"code": "UNSUPPORTED_OPERATION"}}, status_code=501
            )
        from app.player_qa import GenerationFailed

        try:
            return qa.answer(request.question, activity_id)
        except GenerationFailed as exc:
            return JSONResponse(
                {
                    "error": {"code": "GENERATION_FAILED"},
                    "trace": {"generation_attempts": exc.attempts},
                },
                status_code=502,
            )

    def answer(request: AnswerRequest):
        return generate(request, request.activity_id)

    def pipeline(request: PipelineRequest):
        return generate(request)

    @app.post("/eval/organize")
    def unsupported():
        return JSONResponse(
            {"error": {"code": "UNSUPPORTED_OPERATION"}}, status_code=501
        )

    app.post("/eval/answer")(unsupported if qa is None else answer)
    app.post("/eval/pipeline")(unsupported if qa is None else pipeline)

    return app
