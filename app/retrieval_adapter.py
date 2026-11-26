"""Thin, search-only HTTP evaluation transport; never receives gold answers."""

import time
from datetime import datetime

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from app.retrieval import rank
from app.search import search_catalog


class SearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str = Field(max_length=500)
    mode: str


def create_adapter(engine, embeddings, info, model_revision, composition):
    app = FastAPI()

    @app.get("/eval/info")
    def metadata():
        return info

    @app.post("/eval/search")
    def search(request: SearchRequest):
        started = time.perf_counter()
        if request.mode not in {info["mode"], "keyword"}:
            return JSONResponse(
                {"error": {"code": "UNSUPPORTED_MODE"}}, status_code=400
            )
        with engine.connect() as connection:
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

    @app.post("/eval/answer")
    @app.post("/eval/organize")
    def unsupported():
        return JSONResponse(
            {"error": {"code": "UNSUPPORTED_OPERATION"}}, status_code=501
        )

    return app
