from pathlib import Path

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError

from app.embedding_models import DEFAULT_E5_REVISION

ROOT = Path(__file__).resolve().parent.parent


def postgres_url(value: SecretStr | str, database: str) -> URL:
    raw = value.get_secret_value() if isinstance(value, SecretStr) else value
    try:
        url = make_url(raw)
    except ArgumentError:
        raise ValueError("Invalid PostgreSQL connection URL") from None
    if url.drivername not in {"postgresql", "postgresql+psycopg"}:
        raise ValueError("Use PostgreSQL with the synchronous psycopg driver")
    if url.database != database:
        raise ValueError(f"This connection must target {database}")
    return url.set(drivername="postgresql+psycopg")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        hide_input_in_errors=True,
    )

    maple_py_database_url: SecretStr | None = None
    maple_test_database_url: SecretStr | None = None
    maple_py_read_only: bool = False
    maple_py_port: int = Field(default=3221, ge=1, le=65535)
    qa_embedding_revision: str = Field(
        default=DEFAULT_E5_REVISION, pattern=r"^[0-9a-f]{40}$"
    )
    qa_daily_limit: int = Field(default=50, ge=0)
    discord_webhook_url: SecretStr | None = None
    notice_alert_interval_minutes: int = Field(default=30, ge=10)
    notice_recheck_hours: int = Field(default=6, ge=1)

    @field_validator("discord_webhook_url", mode="before")
    @classmethod
    def webhook_url(cls, value):
        from app.discord_webhook import checked_webhook

        raw = value.get_secret_value() if isinstance(value, SecretStr) else value
        if raw is None or raw == "":
            return None
        return checked_webhook(raw)

    @field_validator("maple_py_database_url", "maple_test_database_url", mode="before")
    @classmethod
    def empty_url(cls, value):
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("maple_py_database_url")
    @classmethod
    def development_database(cls, value):
        if value is not None:
            postgres_url(value, "maple_py")
        return value

    @field_validator("maple_test_database_url")
    @classmethod
    def test_database(cls, value):
        if value is not None:
            postgres_url(value, "maple_test")
        return value
