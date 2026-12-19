"""Private discovery pages; network work runs before opening a transaction."""

from pathlib import Path
from typing import Annotated

from fastapi import Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy import select
from sqlalchemy.engine import Connection

from app import models as m
from app import summary_jobs
from app.discovery import (
    CHANGES,
    OUTCOMES,
    category,
    error_message,
    notice_detail,
    run_import,
)
from app.hidden_notice_actions import (
    hidden_notice_view,
    queue_hidden_notices,
    set_navigation_skip,
)
from app.images import official_image_url
from app.node_backup.html import review_blocks
from app.notice_changes import recent_changes
from app.notice_jobs import (
    DiscoveryBusy,
    MissingJob,
    batch_gate,
    check_notices,
    discovery_progress,
    discovery_view,
    process_batch,
    remove_job,
)
from app.notice_list import discovery_window
from app.official_http import announcement_url
from app.periods import TAIPEI
from app.unmatched_notices import UnmatchedError, rematch, set_ignored, unmatched_view
from app.writes import require_private_page, require_write, safe_back, watch_form


def summary_count(connection, read_only):
    if read_only or not summary_jobs.available(connection):
        return 0
    return sum(
        c["category"] in {"official_updated", "not_generated"}
        for c in summary_jobs.inventory(connection)
    )


def discover_transactions(request: Request):
    database = request.app.state.database
    if database.engine is None:
        raise HTTPException(503, "尚未設定公告資料庫")
    return database.engine.begin


def discover_gate(request: Request):
    def gate():
        engine = request.app.state.database.engine
        if engine is None:
            raise HTTPException(503, "尚未設定公告資料庫")
        return batch_gate(engine)

    return gate


def require_discovery_write(request: Request):
    require_private_page(request)
    require_write(request)


def install_discovery(app, templates, clock, connection_dependency):
    from app.split_routes import install_splits

    install_splits(
        app,
        templates,
        clock,
        connection_dependency,
        discover_transactions,
        discover_gate,
        require_discovery_write,
    )
    templates.env.filters["taipei_time"] = lambda value: value.astimezone(
        TAIPEI
    ).strftime("%Y/%m/%d %H:%M")

    @app.exception_handler(UnmatchedError)
    async def unmatched_error(request: Request, error):
        from fastapi.responses import JSONResponse

        return JSONResponse({"detail": str(error)}, status_code=error.status)

    @app.post(
        "/discover/{nid}/rematch", dependencies=[Depends(require_discovery_write)]
    )
    @app.post("/discover/{nid}/ignore", dependencies=[Depends(require_discovery_write)])
    @app.post(
        "/discover/{nid}/unignore", dependencies=[Depends(require_discovery_write)]
    )
    def unmatched_action(
        request: Request,
        nid: str,
        form: Annotated[dict, Depends(watch_form)],
        transactions: Annotated[object, Depends(discover_transactions)],
        gate: Annotated[object, Depends(discover_gate)],
    ):
        action = request.url.path.rsplit("/", 1)[1]
        if form.get("action") != [action]:
            raise HTTPException(422, "不支援的公告動作。")
        with gate():
            with transactions() as connection:
                if action == "rematch":
                    rematch(connection, nid, clock())
                else:
                    set_ignored(connection, nid, action == "ignore")
        return RedirectResponse("/discover/" + nid, status_code=303)

    @app.get("/discover.js", dependencies=[Depends(require_private_page)])
    def discovery_script():
        return Response(
            (Path(__file__).parent / "static/discover.js").read_text(encoding="utf-8"),
            media_type="text/javascript",
        )

    @app.exception_handler(DiscoveryBusy)
    async def busy_error(request: Request, error):
        return templates.TemplateResponse(
            request=request,
            name="error.html",
            status_code=409,
            context={"error_title": "正在處理中", "message": "正在處理中"},
        )

    @app.exception_handler(MissingJob)
    async def missing_job(request: Request, error):
        return templates.TemplateResponse(
            request=request,
            name="error.html",
            status_code=404,
            context={"error_title": "找不到公告工作", "message": str(error)},
        )

    def need_connection(connection):
        if connection is None:
            raise HTTPException(503, "尚未設定公告資料庫")
        return connection

    def listing(request, connection, error=None, value="", message=None):
        return templates.TemplateResponse(
            request=request,
            name="discover.html",
            status_code=422 if error else 200,
            context={
                **discovery_view(
                    need_connection(connection),
                    request.query_params.get("kind", "version"),
                    request.query_params.get("page", "1"),
                    request.query_params.get("ignored"),
                ),
                **hidden_notice_view(need_connection(connection), clock()),
                "window": discovery_window(clock()),
                "error": error,
                "value": value,
                "message": message,
                "category": category,
                "outcomes": OUTCOMES,
                "alert_view": request.app.state.notice_alerts.view(connection),
                "alert_test_sent": request.query_params.get("alert_test") == "sent",
                "progress": discovery_progress(
                    connection,
                    app.state.discovery_worker.current
                    if app.state.discovery_worker
                    else None,
                ),
                "recheck_hours": app.state.notice_recheck_hours,
                "unmatched_notices": unmatched_view(connection),
                "summary_count": summary_count(connection, request.app.state.read_only),
                "recent_changes": recent_changes(connection, clock()),
                "auto_check": app.state.notice_schedule.view(connection, clock()),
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

    @app.get("/discover/status.json", dependencies=[Depends(require_private_page)])
    def discover_status(
        connection: Annotated[Connection | None, Depends(connection_dependency)],
    ):
        from fastapi.responses import JSONResponse

        data = discovery_progress(
            need_connection(connection),
            app.state.discovery_worker.current if app.state.discovery_worker else None,
        )
        # Only progress, current title and public result labels are exposed.
        return JSONResponse(
            {k: v for k, v in data.items() if k not in {"new_count", "tracked_count"}},
            headers={"Cache-Control": "no-store"},
        )

    @app.post(
        "/discover/alerts/test",
        dependencies=[Depends(require_private_page), Depends(require_discovery_write)],
    )
    def test_notification(request: Request, form: Annotated[dict, Depends(watch_form)]):
        if form.get("action") != ["test"]:
            raise HTTPException(422, "請使用傳送測試訊息按鈕。")
        request.app.state.notice_alerts.send_test()
        return RedirectResponse("/discover?alert_test=sent", status_code=303)

    @app.post(
        "/discover/navigation/queue", dependencies=[Depends(require_discovery_write)]
    )
    def queue_navigation(
        form: Annotated[dict, Depends(watch_form)],
        transactions: Annotated[object, Depends(discover_transactions)],
        gate: Annotated[object, Depends(discover_gate)],
    ):
        with gate():
            with transactions() as connection:
                queue_hidden_notices(connection, form.get("urls", []), clock())
        if app.state.discovery_worker:
            app.state.discovery_worker.enqueue()
        return RedirectResponse("/discover", status_code=303)

    @app.post(
        "/discover/navigation/skip", dependencies=[Depends(require_discovery_write)]
    )
    @app.post(
        "/discover/navigation/unskip", dependencies=[Depends(require_discovery_write)]
    )
    def skip_navigation(
        request: Request,
        form: Annotated[dict, Depends(watch_form)],
        transactions: Annotated[object, Depends(discover_transactions)],
        gate: Annotated[object, Depends(discover_gate)],
    ):
        with gate():
            with transactions() as connection:
                set_navigation_skip(
                    connection,
                    form.get("url", []),
                    request.url.path.endswith("/skip"),
                    clock(),
                )
        return RedirectResponse("/discover", status_code=303)

    @app.post("/discover", dependencies=[Depends(require_discovery_write)])
    @app.post("/discover/import", dependencies=[Depends(require_discovery_write)])
    def discover_import(
        request: Request,
        form: Annotated[dict, Depends(watch_form)],
        transactions: Annotated[object, Depends(discover_transactions)],
        gate: Annotated[object, Depends(discover_gate)],
    ):
        value = form.get("url", [""])[0]
        try:
            url = announcement_url(value)
        except ValueError as error:
            with transactions() as connection:
                return listing(request, connection, str(error), value)
        with gate():
            nid = run_import(transactions, url, app.state.official_http, clock)
        return RedirectResponse(safe_back("/discover/" + nid), status_code=303)

    @app.post("/discover/{nid}/retry", dependencies=[Depends(require_discovery_write)])
    def discover_retry(
        nid: str,
        form: Annotated[dict, Depends(watch_form)],
        transactions: Annotated[object, Depends(discover_transactions)],
        gate: Annotated[object, Depends(discover_gate)],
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
        with gate():
            run_import(transactions, canonical, app.state.official_http, clock)
        return RedirectResponse(safe_back("/discover/" + nid), status_code=303)

    @app.post("/discover/check", dependencies=[Depends(require_discovery_write)])
    def discover_check(
        form: Annotated[dict, Depends(watch_form)],
        transactions: Annotated[object, Depends(discover_transactions)],
        gate: Annotated[object, Depends(discover_gate)],
    ):
        check_notices(
            transactions,
            app.state.official_http,
            clock,
            gate,
            recheck_hours=app.state.notice_recheck_hours,
        )
        if app.state.discovery_worker:
            app.state.discovery_worker.enqueue()
        return RedirectResponse(safe_back("/discover"), status_code=303)

    @app.post("/discover/continue", dependencies=[Depends(require_discovery_write)])
    def discover_continue(
        form: Annotated[dict, Depends(watch_form)],
        transactions: Annotated[object, Depends(discover_transactions)],
        gate: Annotated[object, Depends(discover_gate)],
    ):
        process_batch(transactions, app.state.official_http, clock, gate)
        return RedirectResponse(safe_back("/discover"), status_code=303)

    @app.post(
        "/discover/continue.json", dependencies=[Depends(require_discovery_write)]
    )
    def discover_continue_json(
        form: Annotated[dict, Depends(watch_form)],
        transactions: Annotated[object, Depends(discover_transactions)],
        gate: Annotated[object, Depends(discover_gate)],
    ):
        return process_batch(transactions, app.state.official_http, clock, gate)

    @app.post(
        "/discover/jobs/{nid}/retry", dependencies=[Depends(require_discovery_write)]
    )
    def discover_job_retry(
        nid: str,
        form: Annotated[dict, Depends(watch_form)],
        transactions: Annotated[object, Depends(discover_transactions)],
        gate: Annotated[object, Depends(discover_gate)],
    ):
        process_batch(transactions, app.state.official_http, clock, gate, retry_id=nid)
        return RedirectResponse(safe_back("/discover"), status_code=303)

    @app.post(
        "/discover/jobs/{nid}/removed", dependencies=[Depends(require_discovery_write)]
    )
    def discover_removed(
        nid: str,
        form: Annotated[dict, Depends(watch_form)],
        transactions: Annotated[object, Depends(discover_transactions)],
        gate: Annotated[object, Depends(discover_gate)],
    ):
        remove_job(transactions, nid, clock, gate)
        return RedirectResponse(safe_back("/discover"), status_code=303)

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
                "outcomes": OUTCOMES,
                "error_message": error_message,
                "unmatched_actions_enabled": True,
                "routine_split_enabled": True,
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
