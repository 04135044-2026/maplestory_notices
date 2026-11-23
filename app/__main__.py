import uvicorn

from app.config import Settings
from app.logging import LOGGING_CONFIG, configure_logging


def main() -> None:
    configure_logging()
    settings = Settings()
    uvicorn.run(
        "app.main:create_app",
        factory=True,
        host="127.0.0.1",
        port=settings.maple_py_port,
        log_config=LOGGING_CONFIG,
    )


if __name__ == "__main__":
    main()
