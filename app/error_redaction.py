"""Redact configured credentials and common HTTP credential forms before storage."""

import os
import re

from dotenv import dotenv_values

from app.config import ROOT

MASK = "[已遮蔽]"
SECRET_NAME = re.compile(
    r"(?:^|_)(?:api_?key|key|token|secret|password|webhook)(?:_|$)", re.I
)
VALUE = r"(?:\[已遮蔽\]|[^\s\x22\x27&,;<>}\]]+)"
KEY_VALUE = re.compile(
    r"((?<![a-z0-9_])(?:api[_-]?key|key)\b[\x22\x27]?\s*[:=]\s*[\x22\x27]?)" + VALUE,
    re.I,
)
AUTHORIZATION = re.compile(
    r"((?<![a-z0-9_])authorization\b[\x22\x27]?\s*[:=]\s*[\x22\x27]?)"
    r"(?:[a-z][a-z0-9_-]*\s+)?" + VALUE,
    re.I,
)
BEARER = re.compile(r"((?<![a-z0-9_])bearer\s+[\x22\x27]?)" + VALUE, re.I)
GOOGLE_KEY = re.compile(r"AIza[A-Za-z0-9_-]*")
DISCORD_WEBHOOK = re.compile(
    r"https?://(?:(?:canary|ptb)\.)?discord(?:app)?\.com/api/webhooks/[^\s\x22\x27<>]+",
    re.I,
)


def redact_error_message(value, extra_secrets=()):
    """Keep masks idempotent so generated and imported errors compare identically."""
    message = str(value)
    try:
        configs = (dotenv_values(ROOT / ".env"), os.environ)
        secrets = {
            secret
            for config in configs
            for name, secret in config.items()
            if SECRET_NAME.search(name) and secret and secret != MASK
        }
        secrets.update(secret for secret in extra_secrets if secret and secret != MASK)
    except (OSError, UnicodeError):
        # If configured values cannot be read, do not retain an unverified message.
        return MASK
    # Find every span against the original text: replacing a short configured
    # value must not prevent a later credential pattern from matching its label.
    spans = []
    for pattern in (KEY_VALUE, AUTHORIZATION, BEARER):
        spans.extend((match.end(1), match.end()) for match in pattern.finditer(message))
    spans.extend(match.span() for match in GOOGLE_KEY.finditer(message))
    spans.extend(match.span() for match in DISCORD_WEBHOOK.finditer(message))
    if secrets:
        pattern = "|".join(
            re.escape(secret) for secret in sorted(secrets, key=len, reverse=True)
        )
        spans.extend(match.span() for match in re.finditer(pattern, message))
    protected = [match.span() for match in re.finditer(re.escape(MASK), message)]
    merged = []
    for start, end in sorted(spans):
        if any(left <= start and end <= right for left, right in protected):
            continue
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    parts, previous = [], 0
    for start, end in merged:
        parts.extend((message[previous:start], MASK))
        previous = end
    parts.append(message[previous:])
    return "".join(parts)[:500]
