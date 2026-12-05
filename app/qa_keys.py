"""Per-request in-memory credential selection and per-credential rate limiting."""

import hashlib
import threading
from dataclasses import dataclass, field

from dotenv import dotenv_values
from pydantic import SecretStr

from app.config import ROOT
from app.player_qa import Generator, RateLimiter
from app.qa_models import configured_models


@dataclass(frozen=True)
class KeySource:
    kind: str
    value: SecretStr = field(repr=False)

    def __post_init__(self):
        if self.kind not in {"網站", "自備"}:
            raise ValueError("Unknown credential source")
        object.__setattr__(
            self,
            "value",
            SecretStr(self.value) if isinstance(self.value, str) else self.value,
        )
        if not self.value.get_secret_value():
            raise ValueError("Credential value is required")

    def secret(self):
        return self.value.get_secret_value()


def site_key_source():
    value = dotenv_values(ROOT / ".env").get("GEMINI_API_KEY")
    return KeySource("網站", value) if value else None


def protect_payload(value, source):
    """Remove the current key even if a provider echoes it outside an error field."""
    if isinstance(value, str):
        return value.replace(source.secret(), "[已遮蔽]")
    if isinstance(value, list):
        return [protect_payload(item, source) for item in value]
    if isinstance(value, dict):
        return {key: protect_payload(item, source) for key, item in value.items()}
    return value


class KeyRateLimiters:
    def __init__(self, factory=RateLimiter):
        self.factory, self._limiters, self._lock = factory, {}, threading.Lock()

    def get(self, source, interval):
        identity = hashlib.sha256(source.secret().encode()).digest()
        with self._lock:
            if identity not in self._limiters:
                self._limiters[identity] = self.factory(interval)
            return self._limiters[identity]


LIMITERS = KeyRateLimiters()


def question_generator(source, on_attempt, *, limiters=LIMITERS):
    models, interval = configured_models("gemini", key_source=source)
    return Generator(
        models,
        limiter=limiters.get(source, interval),
        redaction_secrets=(source.secret(),),
        on_attempt=on_attempt,
    )
