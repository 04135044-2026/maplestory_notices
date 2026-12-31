import logging
import re
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated
from urllib.parse import quote

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from sqlalchemy import select, text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import SQLAlchemyError
from starlette.exceptions import HTTPException as StarletteHTTPException

from app import models as m
from app import routine_ui
from app.activity_titles import activity_title
from app.admin_failures import draft_issue, notice_issue, service_reason, summary_issue
from app.calendar import calendar_month
from app.calendar_display import calendar_selection, present_calendar
from app.calendar_export import EMPTY_SELECTION, clip_export_activity, export_calendar
from app.calendar_export_display import (
    empty_changed,
    has_export_events,
    present_export,
    range_query,
)
from app.calendar_export_display import (
    export_range as resolve_export_range,
)
from app.calendar_export_store import record_exports, saved_exports
from app.config import Settings, postgres_url
from app.corrections import ACTIONS, ORIGINS
from app.dashboard import install_dashboard
from app.db import Database, create_database
from app.discover_routes import install_discovery
from app.discovery_worker import DiscoveryWorker
from app.idle_preload import IdleActivity
from app.image_review import available as image_review_available
from app.image_routes import install_images
from app.images import IMAGE_MIMES
from app.infographic_routes import install_infographics
from app.key_terms import highlight_key_terms, highlight_reward_sentence
from app.list_cards import notice_groups, question_days
from app.manage import apply_edit
from app.model_stats import install_model_stats
from app.note_display import activity_header_rows
from app.notes import activity_note
from app.notice_alert_service import NoticeAlerts
from app.notice_schedule import NoticeSchedule
from app.official_http import OfficialHTTP
from app.overview import reward_context
from app.qa_routes import install_qa
from app.qa_worker import QAWorker
from app.reward_class_routes import install_reward_classes
from app.reward_class_worker import ClassWorker
from app.search import search_catalog
from app.search_terms import REWARD_TYPES, STATUSES, trim_query
from app.summary_routes import install_summaries
from app.summary_worker import SummaryWorker
from app.term_routes import install_terms
from app.watch import bind_watch, current_targets, saved_watches, watch_view
from app.writes import (
    correction_form,
    require_private_page,
    require_write,
    safe_back,
    urlencoded_form,
    watch_form,
)

logger = logging.getLogger(__name__)
templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
templates.env.filters["activity_title"] = activity_title
templates.env.filters["question_days"] = question_days
templates.env.filters["notice_groups"] = notice_groups
templates.env.filters["key_terms"] = highlight_key_terms
templates.env.filters["reward_sentence"] = highlight_reward_sentence


templates.env.globals.update(
    notice_issue=notice_issue,
    service_reason=service_reason,
    summary_issue=summary_issue,
    draft_issue=draft_issue,
)


def valid_span(value):
    """Match JavaScript Number.isInteger, including JSON integral floats."""
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and 1 < value < 1000
        and int(value) == value
    )


templates.env.filters["activity_header_rows"] = activity_header_rows
templates.env.tests["valid_span"] = valid_span
templates.context_processors.append(
    lambda request: {
        "read_only": request.app.state.read_only,
        "maintainer_tools": request.app.state.maintainer_tools,
        "image_review_ready": getattr(request.app.state, "image_review_ready", False),
    }
)


def search_connection(request: Request, q: Annotated[str, Query(max_length=500)] = ""):
    database = request.app.state.database
    if database.engine is None:
        yield None
        return
    try:
        with database.engine.connect() as connection:
            yield connection
    except SQLAlchemyError:
        is_note = request.url.path.startswith(("/activities/", "/api/activities/"))
        is_discover = request.url.path.startswith("/discover")
        is_stats = request.url.path.startswith("/stats/")
        logger.exception(
            "Activity note database query failed"
            if is_note
            else "Notice page database query failed"
            if is_discover
            else "Model statistics database query failed"
            if is_stats
            else "Search database query failed"
        )
        raise HTTPException(
            503,
            "活動頁面暫時無法使用，請稍後再試"
            if is_note
            else "公告頁面暫時無法使用，請稍後再試"
            if is_discover
            else "統計頁面暫時無法使用，請稍後再試"
            if is_stats
            else "搜尋暫時無法使用，請稍後再試",
        ) from None


def create_app(
    settings: Settings | None = None,
    *,
    database: Database | None = None,
    clock=None,
    official_http=None,
    qa_worker=None,
    notice_alerts=None,
    discord_http=None,
    class_worker=None,
    discovery_worker=None,
    notice_schedule=None,
    summary_worker=None,
):
    settings = settings if settings is not None else Settings()
    if database is None:
        url = (
            postgres_url(settings.maple_py_database_url, "maple_py")
            if settings.maple_py_database_url
            else None
        )
        database = create_database(url)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        activity = IdleActivity()
        app.state.idle_activity = activity
        for name in (
            "qa_worker",
            "class_worker",
            "summary_worker",
            "discovery_worker",
            "notice_schedule",
            "notice_alerts",
        ):
            worker = getattr(app.state, name)
            if worker is not None and callable(getattr(worker, "run_once", None)):
                worker.run_once = activity.track(worker.run_once)
        if app.state.qa_worker:
            app.state.qa_worker.idle_activity = activity
            indexer = getattr(app.state.qa_worker, "indexer", None)
            if indexer is not None and callable(getattr(indexer, "run_once", None)):
                indexer.run_once = activity.track(indexer.run_once)
        try:
            if database.engine is not None:
                try:
                    with database.engine.connect() as c:
                        app.state.image_review_ready = image_review_available(c)
                        if (
                            app.state.image_review_ready
                            and app.state.image_worker
                            and not app.state.read_only
                        ):
                            app.state.image_worker.recover()
                except SQLAlchemyError:
                    logger.exception("Image review startup check failed")
            if app.state.qa_worker and not app.state.read_only:
                app.state.qa_worker.start()
            if app.state.class_worker and not app.state.read_only:
                app.state.class_worker.start()
            if app.state.summary_worker and not app.state.read_only:
                app.state.summary_worker.start()
            if app.state.discovery_worker and not app.state.read_only:
                app.state.discovery_worker.start()
            if not app.state.read_only:
                app.state.notice_schedule.start()
            app.state.notice_alerts.start()
            yield
        finally:
            app.state.notice_schedule.close()
            app.state.notice_alerts.close()
            if app.state.qa_worker:
                app.state.qa_worker.close()
            if app.state.class_worker:
                app.state.class_worker.close()
            if app.state.summary_worker:
                app.state.summary_worker.close()
            if app.state.discovery_worker:
                app.state.discovery_worker.close()
            database.close()

    app = FastAPI(title="Maple Python", lifespan=lifespan)
    app.state.idle_activity = IdleActivity()
    from app.recurrence_store import request_anchors

    @app.middleware("http")
    async def recurrence_cache(request, call_next):
        token = request_anchors.set({})
        try:
            with app.state.idle_activity.work(request=True):
                return await call_next(request)
        finally:
            request_anchors.reset(token)

    app.state.database = database
    app.state.image_review_ready = False
    app.state.read_only = settings.maple_py_read_only
    app.state.maintainer_tools = settings.maple_py_maintainer_tools
    app.state.notice_recheck_hours = settings.notice_recheck_hours
    app.state.official_http = (
        official_http if official_http is not None else OfficialHTTP()
    )

    clock = clock or (lambda: datetime.now(UTC))
    app.state.discovery_worker = discovery_worker
    if (
        discovery_worker is None
        and database.engine is not None
        and not settings.maple_py_read_only
    ):
        app.state.discovery_worker = DiscoveryWorker(
            database.engine, app.state.official_http, clock=clock
        )
    app.state.notice_schedule = (
        notice_schedule
        if notice_schedule is not None
        else NoticeSchedule(
            database.engine,
            app.state.official_http,
            app.state.discovery_worker,
            check_time=settings.notice_auto_check_time,
            read_only=settings.maple_py_read_only,
            recheck_hours=settings.notice_recheck_hours,
            clock=clock,
        )
    )
    app.state.notice_alerts = (
        notice_alerts
        if notice_alerts is not None
        else NoticeAlerts(
            database.engine,
            settings,
            app.state.official_http,
            discord_http=discord_http,
            clock=clock,
        )
    )
    app.state.qa_worker = qa_worker
    if (
        qa_worker is None
        and database.engine is not None
        and not settings.maple_py_read_only
    ):
        app.state.qa_worker = QAWorker(
            database.engine, settings.qa_embedding_revision, clock=clock
        )
    install_discovery(app, templates, clock, search_connection)
    install_model_stats(app, templates, clock, search_connection)
    install_qa(app, templates, clock, search_connection, settings)
    install_terms(app, templates, clock, search_connection)
    install_infographics(app, templates, clock, search_connection)
    app.state.class_worker = class_worker
    if (
        class_worker is None
        and database.engine is not None
        and not settings.maple_py_read_only
    ):
        app.state.class_worker = ClassWorker(database.engine, clock=clock)
    install_reward_classes(app, templates, clock, search_connection)
    install_summaries(app, templates, clock, search_connection)
    install_images(app, templates, clock, search_connection, settings)
    install_dashboard(app, templates, clock, search_connection)
    app.state.summary_worker = summary_worker
    if (
        summary_worker is None
        and database.engine is not None
        and not settings.maple_py_read_only
    ):
        app.state.summary_worker = SummaryWorker(database.engine, clock=clock)

    def error_response(request, status_code, detail, headers=None):
        if app.state.read_only and (
            request.url.path == "/qa" or request.url.path.startswith("/qa/")
        ):
            status_code, detail, headers = 404, "找不到這個頁面", None
        if (
            request.url.path.startswith("/activities/")
            and "/infographic" in request.url.path
            and request.headers.get("accept") == "application/json"
        ):
            return JSONResponse(
                {"detail": detail}, status_code=status_code, headers=headers
            )
        hidden_watch = (
            request.url.path == "/watch" and app.state.read_only and status_code == 404
        )
        if (
            request.url.path == "/"
            or request.url.path.startswith("/activities/")
            or hidden_watch
            or request.url.path.startswith("/discover")
            or request.url.path.startswith("/stats/")
            or request.url.path.startswith("/qa")
            or request.url.path.startswith("/terms")
            or request.url.path.startswith("/rewards/classes")
        ):
            return templates.TemplateResponse(
                request=request,
                name="error.html",
                status_code=status_code,
                headers=headers,
                context={
                    "message": detail,
                    "error_title": "找不到這個頁面"
                    if hidden_watch
                    or request.url.path.startswith("/rewards/classes")
                    and status_code == 404
                    or request.url.path.startswith("/terms")
                    and status_code == 404
                    or request.url.path.startswith("/qa")
                    and status_code == 404
                    or request.url.path.startswith("/stats/")
                    and status_code == 404
                    or request.url.path.startswith("/discover")
                    and status_code == 404
                    else "找不到這個活動"
                    if status_code == 404
                    else "公告頁面暫時無法使用"
                    if request.url.path.startswith("/discover")
                    else "活動頁面暫時無法使用"
                    if request.url.path.startswith("/activities/")
                    else "統計頁面暫時無法使用"
                    if request.url.path.startswith("/stats/")
                    else "搜尋暫時無法使用",
                },
            )
        return JSONResponse(
            status_code=status_code, content={"detail": detail}, headers=headers
        )

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, error: StarletteHTTPException):
        return error_response(request, error.status_code, error.detail, error.headers)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, error: RequestValidationError):
        if request.url.path == "/":
            return error_response(request, 422, "搜尋文字不可超過 500 字")
        from fastapi.exception_handlers import request_validation_exception_handler

        return await request_validation_exception_handler(request, error)

    def note_result(connection, activity_id, *, for_display=False, for_manage=False):
        if connection is None:
            raise HTTPException(503, "尚未設定活動資料庫")
        try:
            note = activity_note(
                connection,
                activity_id,
                now=clock(),
                for_display=for_display,
                for_manage=for_manage,
            )
        except ValueError:
            logger.exception("Activity note data is not ready")
            raise HTTPException(503, "活動資料尚未準備好") from None
        if note is None:
            raise HTTPException(404, "找不到這個活動")
        return note

    def watch_data(connection):
        if connection is None:
            raise HTTPException(503, "尚未設定活動資料庫")
        try:
            return current_targets(connection), saved_watches(connection)
        except ValueError:
            raise HTTPException(503, "請重新匯入備份以準備關注資料") from None

    @app.get(
        "/watch",
        response_class=HTMLResponse,
        dependencies=[Depends(require_private_page)],
    )
    def watch_page(
        request: Request,
        connection: Annotated[Connection | None, Depends(search_connection)],
    ):
        rows = results(connection, "", "", "", for_display=True, watched=True)
        saved = saved_watches(connection)
        matched = {row["watch"]["id"] for row in rows}
        rows.extend(
            {
                "kind": record["kind"],
                "missing": True,
                "url": None,
                "reward": None,
                "watch": {**record, "saved": True, "changed": False},
            }
            for key, record in saved.items()
            if key not in matched
        )
        return templates.TemplateResponse(
            request=request,
            name="watch.html",
            context={
                "results": rows,
                "watch_count": len(saved),
                "watch_list": True,
                "back": "/watch",
                "reward_context": reward_context,
            },
        )

    @app.post("/watch", dependencies=[Depends(require_write)])
    @app.post("/watch/seen", dependencies=[Depends(require_write)])
    def watch_write(
        request: Request,
        form: Annotated[dict, Depends(watch_form)],
        connection: Annotated[Connection | None, Depends(search_connection)],
    ):
        if connection is None:
            raise HTTPException(503, "尚未設定活動資料庫")
        key = form.get("id", [""])[0]
        # The same lock serializes imports and user writes until commit.
        connection.execute(text("SELECT pg_advisory_xact_lock(160012)"))
        targets, saved = watch_data(connection)
        if request.url.path.endswith("/seen"):
            if key not in saved or key not in targets:
                raise HTTPException(404, "找不到可關注的項目")
            connection.execute(
                m.watches.update()
                .where(m.watches.c.id == key)
                .values(seen_version=targets[key]["version"])
            )
        elif key in saved:
            connection.execute(m.watches.delete().where(m.watches.c.id == key))
        elif key in targets:
            target = targets[key]
            connection.execute(
                m.watches.insert().values(
                    **{k: target[k] for k in ("id", "kind", "label", "version")},
                    seen_version=target["version"],
                )
            )
            bind_watch(connection, target)
        else:
            raise HTTPException(404, "找不到可關注的項目")
        connection.commit()
        return RedirectResponse(safe_back(form.get("back", [""])[0]), status_code=303)

    @app.get("/api/activities/{activity_id}")
    def note_api(
        activity_id: str,
        connection: Annotated[Connection | None, Depends(search_connection)],
    ):
        return note_result(connection, activity_id)

    def require_maintainer(request: Request):
        if not request.app.state.maintainer_tools:
            raise HTTPException(404, "找不到這個頁面")

    @app.get(
        "/activities/{activity_id}/manage",
        response_class=HTMLResponse,
        dependencies=[Depends(require_maintainer), Depends(require_private_page)],
    )
    def manage_page(
        request: Request,
        activity_id: str,
        connection: Annotated[Connection | None, Depends(search_connection)],
        method: str = "",
    ):
        note = note_result(connection, activity_id, for_manage=True)
        return templates.TemplateResponse(
            request=request,
            name="manage.html",
            context={
                "note": note,
                "actions": ACTIONS,
                "origins": ORIGINS,
                "open_method": method,
            },
        )

    @app.post(
        "/activities/{activity_id}/manage",
        dependencies=[Depends(require_maintainer), Depends(require_write)],
    )
    def manage_write(
        activity_id: str,
        form: Annotated[dict, Depends(correction_form)],
        connection: Annotated[Connection | None, Depends(search_connection)],
    ):
        if connection is None:
            raise HTTPException(503, "尚未設定活動資料庫")
        connection.execute(text("SELECT pg_advisory_xact_lock(160012)"))
        note = note_result(connection, activity_id, for_manage=True)
        mid = apply_edit(connection, note, form)
        connection.commit()
        back = "/activities/" + activity_id + "/manage"
        if mid:
            back += "?method=" + quote(mid, safe="") + "#" + quote(mid, safe="")
        return RedirectResponse(safe_back(back), status_code=303)

    @app.get("/partial.{extension}")
    def partial_asset(extension: str):
        if extension not in {"js", "css"}:
            raise HTTPException(404)
        return Response(
            (Path(__file__).parent / f"static/partial.{extension}").read_text(
                encoding="utf-8"
            ),
            media_type="text/javascript" if extension == "js" else "text/css",
        )

    @app.get("/loading/{filename}")
    def loading_asset(filename: str):
        if filename not in {
            "calendar.svg",
            "filter.svg",
            "chest.svg",
            "chat.svg",
            "chat-search.svg",
            "notice.svg",
        }:
            raise HTTPException(404)
        return Response(
            (Path(__file__).parent / "static/loading" / filename).read_text(
                encoding="utf-8"
            ),
            media_type="image/svg+xml",
        )

    @app.get("/manage.js")
    def manage_script():
        return Response(
            (Path(__file__).parent / "static/manage.js").read_text(encoding="utf-8"),
            media_type="text/javascript",
        )

    @app.get("/images/{sha256}")
    def image_asset(
        sha256: str,
        connection: Annotated[Connection | None, Depends(search_connection)],
    ):
        if not re.fullmatch(r"[0-9a-f]{64}", sha256):
            raise HTTPException(404, "找不到這張圖片")
        if connection is None:
            raise HTTPException(503, "尚未設定活動資料庫")
        asset = (
            connection.execute(
                select(m.image_assets).where(m.image_assets.c.sha256 == sha256)
            )
            .mappings()
            .one_or_none()
        )
        if asset is None or asset["mime"] not in IMAGE_MIMES:
            raise HTTPException(404, "找不到這張圖片")
        return Response(
            bytes(asset["content"]),
            media_type=asset["mime"],
            headers={
                "X-Content-Type-Options": "nosniff",
                "Cache-Control": "public, max-age=31536000, immutable",
            },
        )

    @app.get("/note-images.js")
    def image_loader():
        return Response(
            (Path(__file__).parent / "static/note-images.js").read_text(
                encoding="utf-8"
            ),
            media_type="text/javascript",
        )

    @app.get("/routine.js")
    def routine_script():
        return Response(
            (Path(__file__).parent / "static/routine.js").read_text(encoding="utf-8"),
            media_type="text/javascript",
        )

    @app.post("/activities/{activity_id}/time", dependencies=[Depends(require_write)])
    def change_time(
        request: Request,
        activity_id: str,
        form: Annotated[dict, Depends(correction_form)],
        connection: Annotated[Connection | None, Depends(search_connection)],
    ):
        if connection is None:
            raise HTTPException(503, "尚未設定活動資料庫")
        try:
            saved = routine_ui.submit(connection, activity_id, form)
        except routine_ui.FieldError as error:
            return JSONResponse(
                {"field": error.field, "message": str(error)}, status_code=422
            )
        except ValueError as error:
            raise HTTPException(400, str(error)) from error
        return render_note(request, activity_id, connection, stale=not saved)

    @app.get("/activities/{activity_id}", response_class=HTMLResponse)
    def note_page(
        request: Request,
        activity_id: str,
        connection: Annotated[Connection | None, Depends(search_connection)],
    ):
        return render_note(request, activity_id, connection)

    def render_note(request, activity_id, connection, *, stale=False):
        note = note_result(connection, activity_id, for_display=True)
        context = {"note": note, "stale": stale}
        if not app.state.read_only and note["methods"]:
            from app.qa_keys import site_key_source
            from app.qa_store import available as qa_available

            context["qa_available"] = qa_available(connection)
            context["qa_key_ready"] = site_key_source() is not None
        if not app.state.read_only and note["methods"]:
            targets, saved = watch_data(connection)
            context["watch"] = watch_view(targets[activity_id], saved)
        return templates.TemplateResponse(
            request=request,
            name="activity.html",
            context=context,
            status_code=409 if stale else 200,
        )

    def results(
        connection,
        q,
        status,
        reward_type,
        *,
        for_display=False,
        now=None,
        watched=False,
        status_counts=None,
    ):
        if connection is None:
            raise HTTPException(503, "尚未設定搜尋資料庫")
        try:
            return search_catalog(
                connection,
                q,
                status,
                reward_type,
                now=now if now is not None else clock(),
                for_display=for_display,
                watched=watched,
                include_watches=not app.state.read_only,
                status_counts=status_counts,
            )
        except ValueError:
            logger.exception("Search data is not ready")
            raise HTTPException(503, "搜尋資料尚未準備好") from None

    @app.get("/api/search")
    def search_api(
        connection: Annotated[Connection | None, Depends(search_connection)],
        q: Annotated[str, Query(max_length=500)] = "",
        status: str = "",
        type: str = "",
        watched: str = "",
    ):
        rows = results(connection, q, status, type, watched=watched == "1")
        return {
            "query": trim_query(q),
            "status": status if status in STATUSES else "",
            "type": type if type in REWARD_TYPES else "",
            "count": len(rows),
            "results": rows,
        }

    def calendar_response(
        request,
        connection,
        data,
        *,
        now,
        bounds,
        export_open="",
        day="",
        watched="",
        notice="",
        expanded="",
        error="",
        selected=(),
        options=None,
        status_code=200,
    ):
        previous = {} if app.state.read_only else saved_exports(connection)
        activities = data.get("export_activities", [])
        export_view = present_export(activities, previous, bounds, now=now)
        export_state = range_query(bounds)
        if export_open or error:
            export_state["export_open"] = "1"
        return templates.TemplateResponse(
            request=request,
            name="calendar.html",
            status_code=status_code,
            context={
                "calendar": present_calendar(
                    data,
                    day=day,
                    watched=watched == "1",
                    notice=notice,
                    expanded=expanded,
                    export_state=export_state,
                ),
                "export_view": export_view,
                "export_bounds": bounds,
                "export_open": export_open or bool(error),
                "export_error": error,
                "export_selected": selected,
                "export_options": options or {},
            },
        )

    @app.get("/calendar", response_class=HTMLResponse)
    def calendar_page(
        request: Request,
        connection: Annotated[Connection | None, Depends(search_connection)],
        month: str = "",
        day: str = "",
        watched: str = "",
        notice: str = "",
        expanded: str = "",
        export_range: str = "",
        export_start: str = "",
        export_end: str = "",
        export_open: str = "",
    ):
        if connection is None:
            raise HTTPException(503, "尚未設定日曆資料庫")
        now = clock()
        month, day = calendar_selection(month, day, now=now)
        data = calendar_month(
            connection, month, now=now, watched=watched == "1", notice=notice
        )
        bounds = resolve_export_range(
            export_range, export_start, export_end, month=month, now=now
        )
        return calendar_response(
            request,
            connection,
            data,
            now=now,
            bounds=bounds,
            export_open=export_open,
            error=bounds["error"],
            status_code=422 if bounds["error"] else 200,
            day=day,
            watched=watched,
            notice=notice,
            expanded=expanded,
        )

    @app.post(
        "/calendar/export",
        dependencies=[Depends(require_private_page), Depends(require_write)],
    )
    def calendar_download(
        request: Request,
        form: Annotated[dict, Depends(urlencoded_form(65536))],
        connection: Annotated[Connection | None, Depends(search_connection)],
    ):
        if connection is None:
            raise HTTPException(503, "尚未設定日曆資料庫")
        now = clock()
        month, day = calendar_selection(
            form.get("month", [""])[0], form.get("day", [""])[0], now=now
        )
        watched, notice, expanded = (
            form.get(key, [""])[0] for key in ("watched", "notice", "expanded")
        )
        connection.execute(text("SELECT pg_advisory_xact_lock(160012)"))
        data = calendar_month(
            connection, month, now=now, watched=watched == "1", notice=notice
        )
        selected = set(form.get("activity", []))
        activities = [
            a for a in data.get("export_activities", []) if a["activity_id"] in selected
        ]
        options = {
            a["activity_id"]: [
                f
                for f, key in (("WEEKLY", "weekly"), ("DAILY", "daily"))
                if a["activity_id"] in form.get(key, [])
            ]
            for a in data.get("export_activities", [])
        }
        # Always validate the actual POST bounds, even if a shortcut was sent.
        bounds = resolve_export_range(
            "custom",
            form.get("export_start", [""])[0],
            form.get("export_end", [""])[0],
            month=month,
            now=now,
        )
        for mode in ("today", "month", "all"):
            candidate = resolve_export_range(mode, month=month, now=now)
            if not bounds["error"] and all(
                bounds[key] == candidate[key] for key in ("start", "end")
            ):
                bounds["mode"] = mode
                break
        actual = []
        if not bounds["error"]:
            actual = [
                a
                for a in activities
                if has_export_events(
                    clip_export_activity(a, bounds["start"], bounds["end"], now=now),
                    options.get(a["activity_id"], []),
                )
            ]
        if bounds["error"] or not actual:
            return calendar_response(
                request,
                connection,
                data,
                now=now,
                bounds=bounds,
                day=day,
                watched=watched,
                notice=notice,
                expanded=expanded,
                error=bounds["error"] or EMPTY_SELECTION,
                selected=selected,
                options=options,
                status_code=422,
            )
        content = export_calendar(
            actual,
            now,
            str(request.base_url).rstrip("/"),
            options,
            start=bounds["start"],
            end=bounds["end"],
        )
        if bounds["start"] is None and bounds["end"] is None:
            previous = saved_exports(connection)
            actual.extend(a for a in activities if empty_changed(a, previous))
        recorded_options = {
            a["activity_id"]: [
                frequency
                for frequency in options.get(a["activity_id"], [])
                if any(
                    r["frequency"] == frequency
                    for r in clip_export_activity(
                        a, bounds["start"], bounds["end"], now=now
                    )["reminders"]
                )
            ]
            for a in actual
        }
        record_exports(connection, actual, recorded_options, now)
        connection.commit()
        return Response(
            content,
            media_type="text/calendar; charset=utf-8",
            headers={
                "Content-Disposition": "attachment; "
                'filename="maplestory-activities.ics"',
                "X-Content-Type-Options": "nosniff",
            },
        )

    @app.get("/api/health")
    def health():
        state = database.check()
        connected = state == "connected"
        return JSONResponse(
            status_code=200 if connected else 503,
            content={
                "service": "maple-python",
                "status": "ok" if connected else "degraded",
                "database": {"connected": connected, "status": state},
            },
        )

    @app.get("/", response_class=HTMLResponse)
    def index(
        request: Request,
        connection: Annotated[Connection | None, Depends(search_connection)],
        q: Annotated[str, Query(max_length=500)] = "",
        status: str = "",
        type: str = "",
        watched: str = "",
    ):
        watched = "" if app.state.read_only else watched
        now = clock()
        from app.home import default_status, notice_cards, week_days
        from app.overview import group_activities, should_group

        status = default_status(request.query_params, q)
        totals = {}
        rows = (
            results(
                connection,
                q,
                status,
                type,
                for_display=True,
                now=now,
                watched=watched == "1",
                status_counts=totals,
            )
            if connection is not None
            else []
        )
        overview = (
            None
            if watched == "1" or not should_group(q, type)
            else group_activities(rows, status=status, now=now)
        )
        counts = [
            {"value": v, "count": totals[v]}
            for v in (
                "進行中",
                "尚未開始",
                "仍可領獎",
                "尚未開領",
                "時間待確認",
                "已結束",
            )
            if totals.get(v)
        ]
        return templates.TemplateResponse(
            request=request,
            name="index.html",
            context={
                "results": rows,
                "query": q,
                "status": status if status in STATUSES else "",
                "type": type if type in REWARD_TYPES else "",
                "statuses": STATUSES,
                "reward_types": REWARD_TYPES,
                "configured": connection is not None,
                "reward_context": reward_context,
                "overview": overview,
                "home_cards": notice_cards(overview, now) if overview else [],
                "status_counts": counts,
                "all_count": totals.get("", 0),
                "week": week_days(
                    lambda month: calendar_month(
                        connection, month, now=now, watched=watched == "1"
                    ),
                    now,
                )
                if connection is not None
                else [],
                "watched": watched == "1",
            },
        )

    @app.exception_handler(Exception)
    async def unhandled_error(request: Request, error: Exception):
        logger.error(
            "Unhandled request error: %s %s",
            request.method,
            request.url.path,
            exc_info=(type(error), error, error.__traceback__),
        )
        return error_response(
            request,
            500,
            "頁面暫時無法使用，請稍後再試"
            if request.url.path == "/" or request.url.path.startswith("/activities/")
            else "Internal server error",
        )

    return app
