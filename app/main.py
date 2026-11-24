import logging
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.engine import Connection
from sqlalchemy.exc import SQLAlchemyError
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.config import Settings, postgres_url
from app.db import Database, create_database
from app.search import search_catalog
from app.search_terms import REWARD_TYPES, STATUSES, trim_query

logger = logging.getLogger(__name__)
templates = Jinja2Templates(directory=Path(__file__).parent / "templates")


def search_connection(request: Request, q: Annotated[str, Query(max_length=500)] = ""):
    database = request.app.state.database
    if database.engine is None:
        yield None
        return
    try:
        with database.engine.connect() as connection:
            yield connection
    except SQLAlchemyError:
        logger.exception("Search database query failed")
        raise HTTPException(503, "搜尋暫時無法使用，請稍後再試") from None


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
        if request.url.path == "/":
            return templates.TemplateResponse(
                request=request,
                name="error.html",
                status_code=status_code,
                headers=headers,
                context={"message": detail},
            )
        return JSONResponse(
            status_code=status_code, content={"detail": detail}, headers=headers
        )

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, error: StarletteHTTPException):
        return error_response(request, error.status_code, error.detail, error.headers)

    def results(connection, q, status, reward_type):
        if connection is None:
            raise HTTPException(503, "尚未設定搜尋資料庫")
        try:
            return search_catalog(connection, q, status, reward_type, now=clock())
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
        rows = results(connection, q, status, type) if connection is not None else []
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
        return error_response(request, 500, "Internal server error")

    return app
