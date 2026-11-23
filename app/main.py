import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.templating import Jinja2Templates

from app.config import Settings, postgres_url
from app.db import Database, create_database

logger = logging.getLogger(__name__)
templates = Jinja2Templates(directory=Path(__file__).parent / "templates")


def create_app(settings: Settings | None = None, *, database: Database | None = None):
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
    def index(request: Request):
        return templates.TemplateResponse(request=request, name="index.html")

    @app.exception_handler(Exception)
    async def unhandled_error(request: Request, error: Exception):
        logger.error(
            "Unhandled request error: %s %s",
            request.method,
            request.url.path,
            exc_info=(type(error), error, error.__traceback__),
        )
        return JSONResponse(
            status_code=500, content={"detail": "Internal server error"}
        )

    return app
