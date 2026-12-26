"""Publish complete pytest failures and skip reasons from CI-generated JUnit."""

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
    chunks = []
    for line in lines:
        # Split long tracebacks as well so every annotation stays bounded.
        chunks.extend(line[i : i + 4000] for i in range(0, len(line), 4000))
    return [
        "::notice title=pytest results::"
        + part.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
        for part in chunks
    ]


if __name__ == "__main__":
    print("\n".join(annotations(report(Path(sys.argv[1])))))
