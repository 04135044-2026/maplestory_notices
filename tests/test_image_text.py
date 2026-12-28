"""Image stage one: fake CLI only and private test schemas."""

import io
import json
import subprocess
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from conftest import seeded_schema
from PIL import Image

from app import image_cli
from app.image_cli import CliFailure
from app.image_jobs import ImageWorker, differences, images, inspect_image, jobs

URL = "https://tw.hicdn.beanfun.com/a.png"


def picture(*, animated=False, size=(160, 120)):
    output = io.BytesIO()
    first = Image.new("RGB", size, "red")
    if animated:
        first.save(
            output,
            format="PNG",
            save_all=True,
            append_images=[Image.new("RGB", size, "blue")],
            duration=100,
        )
    else:
        first.save(output, format="PNG")
    return output.getvalue()


def fake_cli(provider, content, mime, *, classify=False):
    return {
        "data": (
            {"kind": "shop", "title": None, "useful": True, "reason": "商店"}
            if classify
            else {
                "kind": "shop",
                "title": None,
                "text": "文字",
                "rows": [],
                "unreadable": [],
            }
        ),
        "usage": {},
    }


@pytest.fixture
def image_engine(test_database):
    with seeded_schema(test_database, lambda c: None) as (_, _, schema, _):
        yield test_database.engine.execution_options(
            schema_translate_map={None: schema}
        )


def test_image_contract():
    assert inspect_image(picture(animated=True))[1] == "動畫圖片，暫不支援"
    assert inspect_image(picture(size=(149, 100)))[1] == "小圖示，略過"
    assert inspect_image(picture())[1] == ""
    assert differences({"rows": [{"pack": "10"}]}, {"rows": [{"pack": "1"}]}) == [
        "/rows/0/pack"
    ]


@pytest.mark.parametrize("provider", ["claude", "codex"])
@pytest.mark.parametrize("classify", [True, False])
def test_fake_process(monkeypatch, provider, classify):
    monkeypatch.setenv("OPENAI_API_KEY", "secret")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "secret")

    def run(command, **kwargs):
        assert "secret" not in kwargs["env"].values()
        assert kwargs["timeout"] == 240
        assert (
            "--safe-mode" in command
            if provider == "claude"
            else "--ignore-user-config" in command
        )
        data = fake_cli(provider, b"", "image/png", classify=classify)["data"]
        if provider == "codex":
            from pathlib import Path

            Path(command[command.index("-o") + 1]).write_text(json.dumps(data), "utf8")
            output = {"type": "turn.completed", "usage": {}}
        else:
            output = {"type": "result", "structured_output": data}
        return SimpleNamespace(returncode=0, stdout=json.dumps(output), stderr="")

    monkeypatch.setattr(image_cli.subprocess, "run", run)
    assert image_cli.recognize(provider, picture(), "image/png", classify=classify)[
        "data"
    ]


@pytest.mark.parametrize(
    "failure, category",
    [
        ("quota exceeded", "quota"),
        ("please login", "login"),
        ("unavailable", "service"),
    ],
)
def test_cli_errors(monkeypatch, failure, category):
    monkeypatch.setattr(
        image_cli.subprocess,
        "run",
        lambda *a, **k: SimpleNamespace(returncode=1, stdout="", stderr=failure),
    )
    with pytest.raises(CliFailure, match=category):
        image_cli.recognize("claude", picture(), "image/png")


def test_cli_timeout_invalid(monkeypatch):
    def timeout(*a, **k):
        raise subprocess.TimeoutExpired("fake", 240)

    monkeypatch.setattr(image_cli.subprocess, "run", timeout)
    with pytest.raises(CliFailure, match="timeout"):
        image_cli.recognize("codex", picture(), "image/png")
    with pytest.raises(CliFailure, match="invalid_output"):
        image_cli.validate({"kind": "shop"}, image_cli.SCHEMA)


def test_checkpoint_animation_dedupe_and_recovery(image_engine):
    calls = []

    def cli(*a, **k):
        calls.append((a[0], k.get("classify", False)))
        return fake_cli(*a, **k)

    worker = ImageWorker(
        image_engine,
        enabled=True,
        fetch=lambda u: picture(animated="anim" in u),
        cli=cli,
    )
    urls = [URL + "?anim", URL, URL + "?alias"]
    job = worker.create(urls, "classify")
    worker.run(job)
    assert calls == [("claude", True)]
    job = worker.create(urls, "read")
    worker.run(job)
    assert calls == [("claude", True), ("claude", False), ("codex", False)]
    job = worker.create(urls, "read")
    worker.run(job)
    assert len(calls) == 3
    pending = worker.create(urls, "read")
    worker.recover()
    worker.run(pending)
    assert len(calls) == 3
    with image_engine.connect() as c:
        assert (
            c.scalar(sa.select(jobs.c.status).where(jobs.c.id == pending))
            == "interrupted"
        )
        assert "動畫圖片，暫不支援" in list(c.scalars(sa.select(images.c.message)))
    worker.resume(pending)
    worker.run(pending)
    assert len(calls) == 3


def test_quota_and_partial_result(image_engine):
    worker = ImageWorker(
        image_engine, enabled=True, fetch=lambda u: picture(), cli=fake_cli
    )
    worker.run(worker.create([URL], "classify"))

    def quota(provider, *a, **k):
        if provider == "codex":
            raise CliFailure("quota")
        return fake_cli(provider, *a, **k)

    worker.cli = quota
    job = worker.create([URL], "read")
    worker.run(job)
    with image_engine.connect() as c:
        assert c.scalar(sa.select(jobs.c.status).where(jobs.c.id == job)) == "paused"
        assert c.scalar(sa.select(images.c.claude))
        assert c.scalar(sa.select(images.c.codex)) is None
    called = []

    def finish(provider, *a, **k):
        called.append(provider)
        return fake_cli(provider, *a, **k)

    worker.cli = finish
    worker.resume(job)
    worker.run(job)
    assert called == ["codex"]


@pytest.mark.parametrize("options", [{}, {"enabled": True, "read_only": True}])
def test_disabled(options):
    worker = ImageWorker(None, **options)
    with pytest.raises(PermissionError):
        worker.create([URL], "read")
    with pytest.raises(PermissionError):
        worker.select("sha", True)


def test_stop_busy_and_one_provider_failure(image_engine):
    worker = ImageWorker(
        image_engine, enabled=True, fetch=lambda u: picture(), cli=fake_cli
    )
    job = worker.create([URL], "classify")
    with pytest.raises(ValueError):
        worker.create([URL], "read")
    worker.stop(job)
    worker.run(job)
    with image_engine.connect() as c:
        assert c.scalar(sa.select(jobs.c.status).where(jobs.c.id == job)) == "stopped"
    worker.resume(job)
    worker.run(job)

    def fail(provider, *a, **k):
        if provider == "claude":
            raise CliFailure("service")
        return fake_cli(provider, *a, **k)

    worker.cli = fail
    worker.run(worker.create([URL], "read"))
    with image_engine.connect() as c:
        assert c.scalar(sa.select(images.c.codex))
        assert c.scalar(sa.select(images.c.claude)) is None
        assert "只有一家" in c.scalar(sa.select(images.c.message))
        sha = c.scalar(sa.select(images.c.sha256))
    worker.select(sha, False)
    worker.cli = lambda *a, **k: pytest.fail("Deselected image must not call CLI")
    worker.run(worker.create([URL], "read"))


def test_fetch_boundaries(monkeypatch):
    from contextlib import contextmanager

    from app import image_jobs

    @contextmanager
    def stream(method, url, **kwargs):
        assert kwargs == {"timeout": 30, "follow_redirects": False}
        yield SimpleNamespace(
            raise_for_status=lambda: None, iter_bytes=lambda: iter([b"a" * 8, b"b" * 8])
        )

    monkeypatch.setattr(image_jobs.httpx, "stream", stream)
    with pytest.raises(ValueError):
        image_jobs.fetch_image("http://localhost/a")
    monkeypatch.setattr(image_jobs, "MAX_BYTES", 10)
    with pytest.raises(ValueError):
        image_jobs.fetch_image(URL)


def test_missing_cli(monkeypatch):
    def missing(*a, **k):
        raise FileNotFoundError()

    monkeypatch.setattr(image_cli.subprocess, "run", missing)
    with pytest.raises(CliFailure, match="missing_cli"):
        image_cli.recognize("claude", picture(), "image/png")
