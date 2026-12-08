"""Private terminology pages and protected caller-owned POST transactions."""

from typing import Annotated

from fastapi import Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.engine import Connection

from app.notice_jobs import write_lock
from app.term_store import (
    available,
    management_view,
    save_alias,
    save_category_term,
    set_enabled,
)
from app.writes import require_private_page, require_write, watch_form


def term_transactions(request: Request):
    engine = request.app.state.database.engine
    if engine is None:
        raise HTTPException(503, "術語資料庫尚未設定")
    return engine.begin


def install_terms(app, templates, clock, connection_dependency):
    def render(request, connection, *, error=None, status=200):
        return templates.TemplateResponse(
            request=request,
            name="terms.html",
            status_code=status,
            context={**management_view(connection), "term_error": error},
        )

    @app.get(
        "/terms",
        response_class=HTMLResponse,
        dependencies=[Depends(require_private_page)],
    )
    def home(
        request: Request,
        connection: Annotated[Connection | None, Depends(connection_dependency)],
    ):
        return render(request, connection)

    def change(request, kind, ident, form, transactions):
        if kind not in {"aliases", "categories"}:
            raise HTTPException(404, "找不到這種術語")
        try:
            action = form.get("action", ["save"])
            if len(action) != 1 or action[0] not in {"save", "enable", "disable"}:
                raise ValueError("請選擇有效的操作。")
            if action[0] == "save":
                expected = (
                    {"term", "also_find", "exclude_terms"}
                    if kind == "aliases"
                    else {"term", "category"}
                )
            else:
                if ident is None:
                    raise ValueError("請先選擇要啟用或停用的詞。")
                expected = set()
            if set(form) - expected - {"action"} or any(
                len(form.get(k, [])) != 1 for k in expected
            ):
                raise ValueError("表單欄位不完整或重複。")
            values = {k: form[k][0] for k in expected}
            with transactions() as connection:
                if not available(connection):
                    raise HTTPException(503, "請先升級至 0022_search_terms。")
                write_lock(connection)
                if action[0] != "save":
                    set_enabled(
                        connection,
                        "alias" if kind == "aliases" else "category",
                        ident,
                        action[0] == "enable",
                        now=clock(),
                    )
                elif kind == "aliases":
                    save_alias(connection, **values, ident=ident, now=clock())
                else:
                    save_category_term(connection, **values, ident=ident, now=clock())
        except ValueError as exc:
            with transactions() as connection:
                return render(request, connection, error=str(exc), status=422)
        return RedirectResponse("/terms", status_code=303)

    @app.post(
        "/terms/{kind}",
        dependencies=[Depends(require_private_page), Depends(require_write)],
    )
    def add(
        request: Request,
        kind: str,
        form: Annotated[dict, Depends(watch_form)],
        transactions: Annotated[object, Depends(term_transactions)],
    ):
        return change(request, kind, None, form, transactions)

    @app.post(
        "/terms/{kind}/{ident}",
        dependencies=[Depends(require_private_page), Depends(require_write)],
    )
    def edit(
        request: Request,
        kind: str,
        ident: str,
        form: Annotated[dict, Depends(watch_form)],
        transactions: Annotated[object, Depends(term_transactions)],
    ):
        return change(request, kind, ident, form, transactions)
