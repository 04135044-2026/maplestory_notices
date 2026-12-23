"""Private QA pages and protected POST actions; GETs never enqueue work."""

from pathlib import Path
from typing import Annotated

from fastapi import Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.engine import Connection

from app import models as m
from app.notice_jobs import write_lock
from app.qa_history import history, return_url
from app.qa_index import index_plan
from app.qa_keys import site_key_source
from app.qa_store import (
    LABELS,
    answer_view,
    available,
    progress,
    question,
    submit_question,
    used_today,
)
from app.writes import require_private_page, require_write, watch_form


def qa_transactions(request: Request):
    database = request.app.state.database
    if database.engine is None:
        raise HTTPException(503, "問答資料庫尚未設定")
    return database.engine.begin


def install_qa(app, templates, clock, connection_dependency, settings):
    @app.get("/qa/progress.js", dependencies=[Depends(require_private_page)])
    def progress_script():
        return Response(
            (Path(__file__).parent / "static/qa-progress.js").read_text(
                encoding="utf-8"
            ),
            media_type="text/javascript",
        )

    def home_context(connection, params):
        ready = available(connection)
        records = history(connection, params) if ready else None
        return {
            "qa_available": ready,
            "qa_preparing": ready
            and not app.state.read_only
            and app.state.qa_worker is not None
            and app.state.qa_worker.preparing,
            "qa_labels": LABELS,
            "qa_limit": settings.qa_daily_limit,
            "qa_key_ready": site_key_source() is not None,
            "qa_used": used_today(connection, clock()) if ready else 0,
            "qa_missing": index_plan(connection, settings.qa_embedding_revision)[
                "missing_blocks"
            ]
            if ready
            else 0,
            "qa_history": records,
            "qa_index_status": app.state.qa_worker.indexer.view()
            if app.state.qa_worker is not None
            else {"error": None},
        }

    @app.get(
        "/qa", response_class=HTMLResponse, dependencies=[Depends(require_private_page)]
    )
    def home(
        request: Request,
        connection: Annotated[Connection | None, Depends(connection_dependency)],
    ):
        return templates.TemplateResponse(
            request=request,
            name="qa.html",
            context=home_context(connection, request.query_params),
        )

    def enqueue(request, transactions, text, activity_id, include_all=False):
        source = site_key_source()
        worker = request.app.state.qa_worker
        if worker is None:
            raise HTTPException(503, "問答背景服務尚未啟用")
        qid = submit_question(
            transactions,
            text,
            activity_id,
            source,
            clock(),
            settings.qa_daily_limit,
            include_all=include_all,
        )
        worker.enqueue(qid, source)
        return RedirectResponse("/qa/" + qid, status_code=303)

    @app.post(
        "/qa", dependencies=[Depends(require_private_page), Depends(require_write)]
    )
    def ask(
        request: Request,
        form: Annotated[dict, Depends(watch_form)],
        transactions: Annotated[object, Depends(qa_transactions)],
    ):
        if (
            len(form.get("question", [])) != 1
            or len(form.get("activity_id", [""])) != 1
            or form.get("include_all", ["0"]) not in (["0"], ["1"])
        ):
            raise HTTPException(422, "請提供一個問題與活動範圍")
        return enqueue(
            request,
            transactions,
            form["question"][0],
            form.get("activity_id", [""])[0] or None,
            form.get("include_all") == ["1"],
        )

    @app.get(
        "/qa/{question_id}",
        response_class=HTMLResponse,
        dependencies=[Depends(require_private_page)],
    )
    def detail(
        request: Request,
        question_id: str,
        connection: Annotated[Connection | None, Depends(connection_dependency)],
    ):
        row = question(connection, question_id)
        return templates.TemplateResponse(
            request=request,
            name="qa_answer.html",
            context={
                "question": row,
                "qa_progress": progress(connection, row),
                "qa_labels": LABELS,
                "view": answer_view(connection, row) if row["status"] == "done" else {},
            },
        )

    @app.get("/qa/{question_id}/status", dependencies=[Depends(require_private_page)])
    def status(
        question_id: str,
        connection: Annotated[Connection | None, Depends(connection_dependency)],
    ):
        return progress(connection, question(connection, question_id))

    @app.post(
        "/qa/{question_id}/retry",
        dependencies=[Depends(require_private_page), Depends(require_write)],
    )
    def retry(
        request: Request,
        question_id: str,
        form: Annotated[dict, Depends(watch_form)],
        transactions: Annotated[object, Depends(qa_transactions)],
    ):
        with transactions() as connection:
            old = question(connection, question_id)
        if old["status"] != "failed":
            raise HTTPException(409, "只有失敗的問題可以重試")
        return enqueue(
            request,
            transactions,
            old["question"],
            old["activity_id"],
            old["include_all"],
        )

    @app.post(
        "/qa/{question_id}/expand",
        dependencies=[Depends(require_private_page), Depends(require_write)],
    )
    def expand(
        request: Request,
        question_id: str,
        form: Annotated[dict, Depends(watch_form)],
        transactions: Annotated[object, Depends(qa_transactions)],
    ):
        with transactions() as connection:
            old = question(connection, question_id)
        if old["status"] != "done" or not old["refused"] or old["include_all"]:
            raise HTTPException(409, "只有預設範圍找不到答案的問題可擴大範圍")
        return enqueue(request, transactions, old["question"], old["activity_id"], True)

    @app.post(
        "/qa/{question_id}/delete",
        dependencies=[Depends(require_private_page), Depends(require_write)],
    )
    def delete(
        request: Request,
        question_id: str,
        form: Annotated[dict, Depends(watch_form)],
        transactions: Annotated[object, Depends(qa_transactions)],
    ):
        with transactions() as connection:
            write_lock(connection)
            question(connection, question_id)
            connection.execute(
                m.qa_questions.delete().where(m.qa_questions.c.id == question_id)
            )
        if request.app.state.qa_worker:
            request.app.state.qa_worker.forget(question_id)
        return RedirectResponse(
            return_url(form.get("back", ["/qa"])[0]), status_code=303
        )
