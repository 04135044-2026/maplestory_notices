"""Docker source closure and optional AI behavior without external services."""

import fnmatch
import os
import shlex
import shutil
import subprocess
import sys
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock

from app.qa_index_worker import IndexUpdater


def test_missing_ai_index_waits_thirty_minutes(monkeypatch):
    connection = Mock()
    connection.scalar.return_value = False
    loader = Mock(side_effect=ModuleNotFoundError("sentence_transformers"))
    now = datetime.now(UTC)
    monkeypatch.setattr("app.qa_index_worker.index_plan", lambda *a: {"new": [1]})
    updater = IndexUpdater(
        lambda: nullcontext(connection),
        loader,
        "revision",
        lambda: nullcontext(True),
        clock=lambda: now,
    )
    assert updater.run_once() is False
    assert updater.next_check_at == now + timedelta(minutes=30)
    for _ in range(20):
        assert updater.run_once() is False
    assert loader.call_count == 1


def test_docker_local_boundaries():
    compose = Path("compose.yml").read_text(encoding="utf-8")
    assert "127.0.0.1:${MAPLE_DOCKER_PORT:-3222}:8000" in compose
    assert "5432:5432" not in compose
    dockerfile = Path("Dockerfile").read_text(encoding="utf-8")
    assert "USER 10001" in dockerfile
    assert "uv sync --locked --no-dev" in dockerfile
    assert "--all-extras" not in dockerfile
    ignore = Path(".dockerignore").read_text(encoding="utf-8")
    assert ignore.startswith("**\n")
    for private in (".env", "data", ".scratch", "docs"):
        assert f"!{private}" not in ignore


def test_docker_files_have_no_bom():
    for name in (".dockerignore", "Dockerfile", "compose.ci.yml", "compose.yml"):
        assert not Path(name).read_bytes().startswith(b"\xef\xbb\xbf"), name


def test_migration_failure_prevents_server_start():
    compose = Path("compose.yml").read_text(encoding="utf-8")
    assert "alembic upgrade head && exec uvicorn" in compose
    assert "- -ec" in compose
    assert "condition: service_healthy" in compose
    assert "  migrate:" not in compose
    assert "env_file:" not in compose
    assert "env_file:" not in compose


def test_ci_uses_published_port_and_blocks_egress():
    workflow = Path(".github/workflows/ci.yml").read_text(encoding="utf-8")
    override = Path("compose.ci.yml").read_text(encoding="utf-8")
    assert "internal: true" not in override
    assert "com.docker.network.bridge.name: maple-ci0" in override
    assert (
        "-i maple-ci0 ! -o maple-ci0 -m conntrack --ctstate NEW -j REJECT" in workflow
    )
    assert workflow.index("sudo iptables -I") < workflow.index("docker compose up")
    assert "http://127.0.0.1:3222$page" in workflow
    assert "socket.create_connection" in workflow
    assert "python -m scripts.ci_docker_report" in workflow


def image_source_files():
    """Resolve the simple local COPY and ordered ignore rules used by this image."""
    root = Path.cwd()
    rules = Path(".dockerignore").read_text(encoding="utf-8").splitlines()
    selected = {}
    for line in Path("Dockerfile").read_text(encoding="utf-8").splitlines():
        if not line.startswith("COPY "):
            continue
        *sources, destination = shlex.split(line)[1:]
        for source in sources:
            path = root / source
            files = path.rglob("*") if path.is_dir() else [path]
            for file in files:
                if not file.is_file():
                    continue
                relative = file.relative_to(root).as_posix()
                included = True
                for rule in rules:
                    if not rule or rule.startswith("#"):
                        continue
                    allow = rule.startswith("!")
                    pattern = rule.lstrip("!").rstrip("/")
                    parts = relative.split("/")
                    candidates = ["/".join(parts[:i]) for i in range(1, len(parts) + 1)]
                    if any(fnmatch.fnmatchcase(item, pattern) for item in candidates):
                        included = allow
                if included:
                    target = Path(destination) / (
                        file.relative_to(path) if path.is_dir() else file.name
                    )
                    selected[target] = file
    return selected


NO_AI = """
import importlib.abc
import sys
class NoAI(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split('.')[0] in {
            'sentence_transformers', 'langchain_huggingface',
            'langchain_ollama', 'langchain_google_genai',
        }:
            raise ModuleNotFoundError(fullname)
sys.meta_path.insert(0, NoAI())
"""


def test_image_sources_create_app_and_import_without_ai(tmp_path):
    for target, source in image_source_files().items():
        output = tmp_path / target
        output.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, output)
    assert not (tmp_path / ".env").exists()
    assert not (tmp_path / "data").exists()
    script = (
        NO_AI
        + """
from pathlib import Path
sys.path.insert(0, str(Path.cwd()))
import socket
def no_network(*args, **kwargs):
    raise AssertionError('External network is disabled')
socket.create_connection = no_network
socket.socket.connect = no_network
from app.config import Settings
from app.db import Database
from app.main import create_app
import app.main
assert Path(app.main.__file__).is_relative_to(Path.cwd())
app = create_app(Settings(_env_file=None, maple_py_database_url=None,
    maple_test_database_url=None), database=Database())
assert app is not None

# Execute real fetch orchestration and rule parsing; replace only external I/O.
from contextlib import nullcontext
from datetime import UTC, datetime
from unittest.mock import patch
from app.discovery import run_import, prepare_notice
url = 'https://maplestory-event.beanfun.com/Event/E99999999/Index'
html = ('<div class="content"><h1>Test event</h1>'
    '<p>2026/11/01 ~ 2026/12/31</p><p>Test reward</p></div>')
detail = {'title': 'Test event', 'html': html}
now = datetime(2026, 12, 1, tzinfo=UTC)
saved = []
def persist(connection, source, checked_at, fetched, prepared, error, candidate):
    assert error is None
    rows, result = prepare_notice(source, fetched, checked_at)
    assert rows['notices']
    assert result['outcome'] != 'failed'
    saved.append(rows)
    return 'imported'
with patch('app.discovery.fetch_announcement', return_value=detail), \
     patch('app.discovery.record_import', side_effect=persist):
    assert run_import(lambda: nullcontext(None), url, None, lambda: now) == 'imported'
assert len(saved) == 1
"""
    )
    environment = {
        key: value
        for key, value in os.environ.items()
        if key.upper()
        not in {"PYTHONPATH", "MAPLE_PY_DATABASE_URL", "MAPLE_TEST_DATABASE_URL"}
    }
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert {path.name for path in (tmp_path / "eval").iterdir() if path.is_file()} == {
        "reward-classes-principles.md",
        "qa_recovery.py",
    }
