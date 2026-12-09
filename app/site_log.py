"""Daily, redacted stdout/stderr for the background website process."""

import os
import re
import threading
from datetime import datetime
from urllib.parse import quote, quote_plus, unquote, urlsplit

from dotenv import dotenv_values

from app import error_redaction
from app.config import ROOT

DATABASE_URL = re.compile(r"postgres(?:ql)?(?:\+[a-z0-9_]+)?://[^\s\x22\x27<>]+", re.I)
PASSWORD = re.compile(r"(\bpassword\s*=\s*)(?:'[^']*'|\"[^\"]*\"|[^\s;]+)", re.I)


def redact_line(value):
    try:
        # SQLAlchemy URLs include passwords but do not have a secret field name.
        secrets = []
        for config in (dotenv_values(ROOT / ".env"), dict(os.environ)):
            for name, raw in config.items():
                database = name.upper().endswith("DATABASE_URL")
                if raw and (database or error_redaction.SECRET_NAME.search(name)):
                    secrets.append(raw)
                if database and raw:
                    password = urlsplit(raw).password
                    if password:
                        secrets.extend((password, unquote(password)))
        secrets = [
            variant
            for secret in secrets
            for variant in (secret, quote(secret, safe=""), quote_plus(secret, safe=""))
        ]
        value = error_redaction.redact_error_message(value, secrets)
        return PASSWORD.sub(r"\1[已遮蔽]", DATABASE_URL.sub("[已遮蔽]", value))
    except (OSError, UnicodeError, ValueError):
        return error_redaction.MASK


class DailyLog:
    """Buffer partial writes so credentials split across writes remain redacted."""

    encoding = "utf-8"

    def __init__(self, directory, *, clock=None):
        self.directory = directory
        directory.mkdir(parents=True, exist_ok=True)
        self.clock = clock or (lambda: datetime.now().astimezone())
        self.pending = ""
        self.lock = threading.RLock()
        self.redacting = False

    def write(self, value):
        with self.lock:
            self.pending += value
            while "\n" in self.pending:
                line, self.pending = self.pending.split("\n", 1)
                self.record(line.rstrip("\r"))
        return len(value)

    def record(self, line):
        with self.lock:
            now = self.clock()
            path = self.directory / f"site-{now:%Y-%m-%d}.log"
            if self.redacting:
                safe = error_redaction.MASK
            else:
                self.redacting = True
                try:
                    safe = redact_line(line)
                finally:
                    self.redacting = False
            with path.open("a", encoding="utf-8") as output:
                output.write(f"{now.isoformat(timespec='seconds')} {safe}\n")

    def flush(self):
        # Each complete line is persisted immediately. Do not expose partial keys.
        pass

    def finish(self):
        with self.lock:
            if self.pending:
                self.record(self.pending)
                self.pending = ""

    def isatty(self):
        return False
