"""Publish complete pytest failures and skip reasons from CI-generated JUnit."""

import re
import sys
from collections import Counter
from pathlib import Path
from urllib.parse import unquote, urlsplit
from xml.etree import ElementTree as ET


def report(path: Path) -> list[str]:
    try:
        root = ET.parse(path).getroot()
    except (OSError, ET.ParseError):
        return [
            "pytest result unavailable (startup failure, interruption or invalid XML)"
        ]
    counts = Counter()
    skips = Counter()
    details = []
    for case in root.iter("testcase"):
        outcome = next(
            (
                tag
                for tag in ("error", "failure", "skipped")
                if case.find(tag) is not None
            ),
            "passed",
        )
        counts[outcome] += 1
        if outcome == "passed":
            continue
        item = case.find(outcome)
        message = item.get("message", "")
        if outcome == "skipped":
            skips[message] += 1
        else:
            details.append(
                f"{case.get('classname', '')}::{case.get('name', '')}: {message}\n"
                + "".join(item.itertext())
            )
    lines = [
        "pytest: "
        + ", ".join(
            f"{key}={counts[key]}" for key in ("passed", "failure", "skipped", "error")
        )
    ]
    lines.extend(
        f"skipped ({value}): {reason}" for reason, value in sorted(skips.items())
    )
    return lines + details


def annotations(lines: list[str]) -> list[str]:
    text = "\n".join(lines)
    urls = re.findall(r"[a-zA-Z][a-zA-Z0-9+.-]*://[^\s\"'<>]+", text)
    secrets = set()
    for url in urls:
        try:
            password = urlsplit(url).password
            if password:
                secrets.update((password, unquote(password)))
        except ValueError:
            pass
    for url in urls:
        text = text.replace(url, "[connection redacted]")
    for secret in sorted(secrets, key=len, reverse=True):
        text = text.replace(secret, "[password redacted]")
    # One notice avoids GitHub's per-step annotation count limit. Keep all
    # identities first; shorten diagnostics before spending space on tracebacks.
    records = text.splitlines()
    identities = []
    for line in records:
        if "::" in line:
            name, _, reason = line.partition(": ")
            identities.append(name + ": " + reason[:120])
    summary = [line for line in records if line.startswith(("pytest:", "skipped ("))]
    chunks = ["\n".join(summary + identities) + "\n" + text[:2000]]
    return [
        "::notice title=pytest results::"
        + part.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
        for part in chunks
    ]


if __name__ == "__main__":
    print("\n".join(annotations(report(Path(sys.argv[1])))))
