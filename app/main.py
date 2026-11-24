import logging
import re
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from sqlalchemy.engine import Connection
from sqlalchemy.exc import SQLAlchemyError
from starlette.exceptions import HTTPException as StarletteHTTPException

from app import models as m
from app.config import Settings, postgres_url
from app.db import Database, create_database
from app.images import IMAGE_MIMES
from app.notes import activity_note
from app.overview import present_overview, reward_context
from app.search import search_catalog
from app.search_terms import REWARD_TYPES, STATUSES, trim_query

logger = logging.getLogger(__name__)
templates = Jinja2Templates(directory=Path(__file__).parent / "templates")


def valid_span(value):
    """Match JavaScript Number.isInteger, including JSON integral floats."""
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and 1 < value < 1000
        and int(value) == value
    )


templates.env.tests["valid_span"] = valid_span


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
        logger.exception(
            "Activity note database query failed"
            if is_note
            else "Search database query failed"
        )
        raise HTTPException(
            503,
            "活動頁面暫時無法使用，請稍後再試"
            if is_note
            else "搜尋暫時無法使用，請稍後再試",
        ) from None


def create_app(
    settings: Settings | None = None, *, database: Database | None = None, clock=None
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
        try:
            yield
        finally:
            database.close()

    app = FastAPI(title="Maple Python", lifespan=lifespan)
    app.state.database = database
    clock = clock or (lambda: datetime.now(UTC))

    def error_response(request, status_code, detail, headers=None):
        if request.url.path == "/" or request.url.path.startswith("/activities/"):
            return templates.TemplateResponse(
                request=request,
                name="error.html",
                status_code=status_code,
                headers=headers,
                context={
                    "message": detail,
                    "error_title": "找不到這個活動"
                    if status_code == 404
                    else "活動頁面暫時無法使用"
                    if request.url.path.startswith("/activities/")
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

    def note_result(connection, activity_id, *, for_display=False):
        if connection is None:
            raise HTTPException(503, "尚未設定活動資料庫")
        try:
            note = activity_note(
                connection, activity_id, now=clock(), for_display=for_display
            )
        except ValueError:
            logger.exception("Activity note data is not ready")
            raise HTTPException(503, "活動資料尚未準備好") from None
        if note is None:
            raise HTTPException(404, "找不到這個活動")
        return note

    @app.get("/api/activities/{activity_id}")
    def note_api(
        activity_id: str,
        connection: Annotated[Connection | None, Depends(search_connection)],
    ):
        return note_result(connection, activity_id)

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

    @app.get("/activities/{activity_id}", response_class=HTMLResponse)
    def note_page(
        request: Request,
        activity_id: str,
        connection: Annotated[Connection | None, Depends(search_connection)],
    ):
        return templates.TemplateResponse(
            request=request,
            name="activity.html",
            context={"note": note_result(connection, activity_id, for_display=True)},
        )

    def results(connection, q, status, reward_type, *, for_display=False, now=None):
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
    ):
        rows = results(connection, q, status, type)
        return {
            "query": trim_query(q),
            "status": status if status in STATUSES else "",
            "type": type if type in REWARD_TYPES else "",
            "count": len(rows),
            "results": rows,
        }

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
    ):
        now = clock()
        rows = (
            results(connection, q, status, type, for_display=True, now=now)
            if connection is not None
            else []
        )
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
                "overview": present_overview(rows, q, type, status=status, now=now),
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
