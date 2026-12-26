"""Publish allowlisted JUnit diagnostics without exposing assertion payloads."""

import re
import sys
from collections import Counter
from pathlib import Path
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
    for index, case in enumerate(root.iter("testcase"), 1):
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
            category = next(
                (
                    word
                    for word in ("backup", "fixture", "database", "snapshot")
                    if word in message.lower()
                ),
                "other",
            )
            skips[category] += 1
            continue
        # Parameter values and arbitrary exception messages may contain private data.
        name = case.get("name", "").split("[", 1)[0]
        name = name if re.fullmatch(r"test_[A-Za-z0-9_]+", name) else "collection/setup"
        module = case.get("classname", "")
        module = module if re.fullmatch(r"tests\.[A-Za-z0-9_.]+", module) else "tests"
        kind = next(
            (
                word
                for word in (
                    "AssertionError",
                    "ImportError",
                    "ModuleNotFoundError",
                    "TypeError",
                    "ValueError",
                    "RuntimeError",
                    "OperationalError",
                    "TimeoutError",
                    "KeyError",
                    "AttributeError",
                    "PermissionError",
                    "FileNotFoundError",
                )
                if word in message
            ),
            "test/setup failure",
        )
        details.append(f"#{index} {module}::{name}: {kind}")
    lines = [
        "pytest: "
        + ", ".join(
            f"{key}={counts[key]}" for key in ("passed", "failure", "skipped", "error")
        )
    ]
    lines.extend(f"skipped {key}: {value}" for key, value in sorted(skips.items()))
    return lines + details


def annotations(lines: list[str]) -> list[str]:
    # Pack all cases into bounded notices rather than hitting per-step error limits.
    chunks = []
    chunk = ""
    for line in lines:
        if len(chunk) + len(line) > 4000:
            chunks.append(chunk)
            chunk = ""
        chunk += line + "\n"
    if chunk:
        chunks.append(chunk)
    return [
        "::notice title=pytest results::"
        + part.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
        for part in chunks
    ]


if __name__ == "__main__":
    print("\n".join(annotations(report(Path(sys.argv[1])))))
