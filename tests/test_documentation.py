"""Public documentation checks, independent of private snapshots and notes."""

import hashlib
import json
import re
import subprocess
import unicodedata
from pathlib import Path
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
PUBLIC = [
    ROOT / "README.md",
    *sorted((ROOT / "docs/guide").glob("*.md")),
    *sorted((ROOT / "docs/adr").glob("*.md")),
]
IMAGES = [
    ROOT / f"docs/guide/images/{name}.png" for name in ("home", "calendar", "answer")
]


def anchors(text):
    text = re.sub(r"```.*?```", "", text, flags=re.S)
    result = set()
    counts = {}
    for heading in re.findall(r"^#{1,6} (.+)$", text, re.M):
        slug = "".join(
            char
            for char in heading.lower().replace(" ", "-")
            if char in "-_" or unicodedata.category(char)[0] in "LN"
        )
        count = counts.get(slug, 0)
        counts[slug] = count + 1
        result.add(f"{slug}-{count}" if count else slug)
    return result


def test_public_document_links():
    tracked = set(
        subprocess.check_output(["git", "ls-files", "-z"], cwd=ROOT)
        .decode()
        .split("\0")
    )
    # Explicit publication manifest accepts new guide files before staging;
    # it never admits other untracked/private files as link targets.
    publishable = tracked | {p.relative_to(ROOT).as_posix() for p in PUBLIC + IMAGES}
    assert len(PUBLIC) == 10
    for path in PUBLIC:
        text = path.read_text(encoding="utf-8")
        assert not text.startswith("\ufeff")
        for link in re.findall(r"\]\(([^)]+)\)", text):
            url = urlsplit(link)
            if url.scheme or url.netloc:
                continue
            target = (path.parent / unquote(url.path)).resolve() if url.path else path
            assert target.is_relative_to(ROOT), (path, link)
            assert target.is_file(), (path, link)
            assert target.relative_to(ROOT).as_posix() in publishable, (path, link)
            if url.fragment:
                assert unquote(url.fragment) in anchors(target.read_text("utf-8")), (
                    path,
                    link,
                )


def test_public_scope_and_privacy():
    for path in PUBLIC:
        text = path.read_text("utf-8")
        assert not re.search(r"(?<![A-Za-z])[A-Za-z]:[\\/]|/Users/|/home/", text)
        assert not re.search(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}", text)
        assert not re.search(r"工單\s*\d+", text)
    ignored = (
        subprocess.run(
            ["git", "check-ignore", "--stdin", "-z"],
            cwd=ROOT,
            input=b"docs/private.md\0docs/agents/test.md\0AGENTS.md\0GLOSSARY.md\0SPEC.md\0",
            capture_output=True,
            check=True,
        )
        .stdout.rstrip(b"\0")
        .split(b"\0")
    )
    assert len(ignored) == 5
    allowed = subprocess.run(
        ["git", "check-ignore", "docs/guide/test.md", "docs/adr/test.md"],
        cwd=ROOT,
        capture_output=True,
    )
    assert allowed.returncode == 1


def test_backup_mcp_and_evaluation_entrypoints():
    readme = PUBLIC[0].read_text("utf-8")
    assert "docs/guide/mcp.md" in readme
    assert "docs/guide/maintenance.md#備份與還原" in readme
    maintenance = (ROOT / "docs/guide/maintenance.md").read_text("utf-8")
    assert "pg_dump -h" in maintenance and "pg_restore -h" in maintenance
    assert "請先停止 Python 網站" in maintenance
    evaluation = (ROOT / "docs/guide/evaluation.md").read_text("utf-8")
    for value in ("0.182870", "0.673611", "0.500000", "0.739130", "36", "25", "22"):
        assert value in evaluation


def test_preserved_commands_settings_and_results():
    baseline = json.loads(
        (ROOT / "tests/documentation_baseline.json").read_text("utf-8")
    )
    combined = "\n".join(p.read_text("utf-8") for p in PUBLIC)
    hashes = {
        hashlib.sha256(block.strip().encode()).hexdigest()
        for block in re.findall(r"```[^\n]*\n(.*?)```", combined, re.S)
    }
    assert set(baseline["blocks"]) <= hashes
    for name in baseline["variables"]:
        assert re.search(rf"\b{re.escape(name)}\b", combined)
    evaluation = (ROOT / "docs/guide/evaluation.md").read_text("utf-8")
    assert [line for line in evaluation.splitlines() if line.startswith("|")] == (
        baseline["evaluation_rows"]
    )
