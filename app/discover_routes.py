"""Private discovery pages; network work runs before opening a transaction."""

from typing import Annotated

from fastapi import Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.engine import Connection

from app import models as m
from app.discovery import (
    CHANGES,
    OUTCOMES,
    category,
    error_message,
    notice_detail,
    recent_notices,
    run_import,
)
from app.images import official_image_url
from app.node_backup.html import review_blocks
from app.official_http import announcement_url
from app.writes import require_private_page, require_write, safe_back, watch_form


def discover_transactions(request: Request):
    database = request.app.state.database
    if database.engine is None:
        raise HTTPException(503, "尚未設定公告資料庫")
    return database.engine.begin


def install_discovery(app, templates, clock, connection_dependency):
    def need_connection(connection):
        if connection is None:
            raise HTTPException(503, "尚未設定公告資料庫")
        return connection

    def listing(request, connection, error=None, value=""):
        return templates.TemplateResponse(
            request=request,
            name="discover.html",
            status_code=422 if error else 200,
            context={
                "entries": recent_notices(need_connection(connection)),
                "error": error,
                "value": value,
                "category": category,
                "outcomes": OUTCOMES,
            },
        )

    @app.get(
        "/discover",
        response_class=HTMLResponse,
        dependencies=[Depends(require_private_page)],
    )
    def discover_page(
        request: Request,
        connection: Annotated[Connection | None, Depends(connection_dependency)],
    ):
        return listing(request, connection)

    @app.post("/discover", dependencies=[Depends(require_write)])
    @app.post("/discover/import", dependencies=[Depends(require_write)])
    def discover_import(
        request: Request,
        form: Annotated[dict, Depends(watch_form)],
        transactions: Annotated[object, Depends(discover_transactions)],
    ):
        value = form.get("url", [""])[0]
        try:
            url = announcement_url(value)
        except ValueError as error:
            with transactions() as connection:
                return listing(request, connection, str(error), value)
        nid = run_import(transactions, url, app.state.official_http, clock)
        return RedirectResponse(safe_back("/discover/" + nid), status_code=303)

    @app.post("/discover/{nid}/retry", dependencies=[Depends(require_write)])
    def discover_retry(
        nid: str,
        form: Annotated[dict, Depends(watch_form)],
        transactions: Annotated[object, Depends(discover_transactions)],
    ):
        with transactions() as connection:
            url = connection.scalar(
                select(m.notices.c.url)
                .join(
                    m.notice_registry, m.notices.c.id == m.notice_registry.c.notice_id
                )
                .where(m.notices.c.id == nid)
            )
        if url is None:
            raise HTTPException(404, "找不到這篇公告")
        # The lookup transaction has ended before fetching anything.
        canonical = announcement_url(url)
        run_import(transactions, canonical, app.state.official_http, clock)
        return RedirectResponse(safe_back("/discover/" + nid), status_code=303)

    @app.get(
        "/discover/{nid}",
        response_class=HTMLResponse,
        dependencies=[Depends(require_private_page)],
    )
    def discover_detail(
        request: Request,
        nid: str,
        connection: Annotated[Connection | None, Depends(connection_dependency)],
    ):
        detail = notice_detail(need_connection(connection), nid)
        if detail is None:
            raise HTTPException(404, "找不到這篇公告")
        return templates.TemplateResponse(
            request=request,
            name="discover_detail.html",
            context={
                **detail,
                "category": category,
                "changes": CHANGES,
                "error_message": error_message,
            },
        )

    @app.get(
        "/discover/{nid}/original",
        response_class=HTMLResponse,
        dependencies=[Depends(require_private_page)],
    )
    def discover_original(
        request: Request,
        nid: str,
        connection: Annotated[Connection | None, Depends(connection_dependency)],
        snapshot: str = "",
    ):
        connection = need_connection(connection)
        query = (
            select(
                m.source_snapshots.c.html, m.source_snapshots.c.id, m.notices.c.title
            )
            .join(m.notices, m.source_snapshots.c.notice_id == m.notices.c.id)
            .join(m.notice_registry, m.notices.c.id == m.notice_registry.c.notice_id)
            .where(m.notices.c.id == nid)
        )
        query = (
            query.where(m.source_snapshots.c.id == snapshot)
            if snapshot
            else query.where(m.source_snapshots.c.id == m.notice_registry.c.snapshot_id)
        )
        source = connection.execute(query).mappings().first()
        if source is None:
            raise HTTPException(404, "找不到已保存的原文")
        return templates.TemplateResponse(
            request=request,
            name="discover_original.html",
            context={
                "nid": nid,
                "title": source["title"],
                "source": source["html"].decode("utf-8", errors="replace"),
                "blocks": [
                    {
                        "structure": block,
                        "text": block["text"],
                        "images": [
                            {"src": url, "caption": "官方原圖"}
                            for url in block["images"]
                            if official_image_url(url)
                        ],
                    }
                    for _, block in review_blocks(
                        source["html"].decode("utf-8", errors="replace")
                    )[1]
                ],
            },
        )
