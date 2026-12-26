"""Publish bounded, redacted Docker diagnostics without exposing raw logs."""

import re
import subprocess
from urllib.parse import unquote, urlsplit


def diagnostics() -> str:
    sections = []
    for args in (("ps", "-a"), ("logs", "--no-color", "--tail", "12")):
        try:
            result = subprocess.run(
                ["docker", "compose", *args],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=20,
                check=False,
            )
            sections.append(" ".join(args) + "\n" + result.stdout + result.stderr)
        except (OSError, subprocess.TimeoutExpired):
            sections.append(" ".join(args) + ": diagnostics unavailable")
    return "\n".join(sections)


def annotation(text: str) -> str:
    urls = re.findall(r"[a-zA-Z][a-zA-Z0-9+.-]*://[^\s\"'<>]+", text)
    secrets = {"local-container-only"}
    for url in urls:
        try:
            password = urlsplit(url).password
            if password:
                secrets.update((password, unquote(password)))
        except ValueError:
            pass
    safe = text
    for url in urls:
        safe = safe.replace(url, "[connection redacted]")
    for secret in sorted(secrets, key=len, reverse=True):
        safe = safe.replace(secret, "[password redacted]")
    safe = re.sub(r"(?i)(password\s*[=:]\s*)[^\s,;]+", r"\1[redacted]", safe)
    safe = "\n".join(line[:1000] for line in safe.splitlines())[:12000]
    safe = safe.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
    return "::error title=Docker diagnostics::" + safe


if __name__ == "__main__":
    print(annotation(diagnostics()))
