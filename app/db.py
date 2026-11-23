import logging

from sqlalchemy import Engine, create_engine, text
from sqlalchemy.engine import URL
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import sessionmaker

logger = logging.getLogger(__name__)


class Database:
    def __init__(self, engine: Engine | None = None):
        self.engine = engine
        self.sessions = sessionmaker(engine, expire_on_commit=False) if engine else None

    def check(self) -> str:
        if self.engine is None:
            return "not_configured"
        try:
            with self.engine.connect() as connection:
                connection.execute(text("SELECT 1"))
            return "connected"
        except SQLAlchemyError:
            logger.exception("Database health check failed")
            return "unavailable"

    def close(self) -> None:
        if self.engine is not None:
            self.engine.dispose()


def create_database(url: URL | None) -> Database:
    if url is None:
        return Database()
    return Database(
        create_engine(
            url,
            pool_pre_ping=True,
            hide_parameters=True,
            connect_args={"connect_timeout": 3},
        )
    )
