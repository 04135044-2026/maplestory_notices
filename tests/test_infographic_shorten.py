"""No subscription, user config, or CLI process required."""

import json
import subprocess
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_infographic_page import chosen
from test_node_import import frozen_backup as frozen_backup
from test_node_import import imported as imported
from test_node_import import imported_store as imported_store
from test_watch import client as client

from app import image_cli
from app import infographic_shorten as ai
from app.infographic import version_history
from app.infographic_documents import Settings

OUTPUT = {
    "requirements": ["先報名"],
    "steps": ["登記"],
    "limits": [],
    "extra_title": "",
    "extra": "",
    "advice": "",
    "rewards": {},
}


@pytest.fixture
def cache(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    folder = tmp_path / ".codex"
    folder.mkdir()
    return folder / "models_cache.json"


def test_menu_and_subscription_commands(cache, monkeypatch):
    assert list(ai.models()["Claude"]) == ["sonnet", "haiku", "opus", "fable"]
    assert ai.models()["Codex"] == {"": "帳號預設"}
    cache.write_text("bad", "utf8")
    assert list(ai.models()["Codex"]) == [""]
    cache.write_text(
        json.dumps(
            {
                "models": [
                    dict(slug="demo", display_name="Test", visibility="list"),
                    dict(slug="other", display_name="Other", visibility="hide"),
                ]
            }
        ),
        "utf8",
    )
    assert ai.models()["Codex"] == {"demo": "Test"}
    calls = []

    def fake(args, **options):
        calls.append(args)
        assert not {"OPENAI_API_KEY", "ANTHROPIC_API_KEY"} & options["env"].keys()
        assert 0 < options["timeout"] <= 120
        assert "--image" not in args
        if "auth" in args:
            data = {"loggedIn": True, "authMethod": "claude.ai"}
        elif "-p" in args:
            assert args[args.index("--model") + 1] == "opus"
            assert len(json.loads(options["input"])["message"]["content"]) == 1
            data = {
                "type": "result",
                "structured_output": OUTPUT,
                "modelUsage": {"claude-opus-test": {}},
            }
        else:
            assert args[args.index("--model") + 1] == "demo"
            assert 'forced_login_method="chatgpt"' in args
            Path(args[args.index("-o") + 1]).write_text(json.dumps(OUTPUT), "utf8")
            data = {"model": "demo-resolved"}
        return SimpleNamespace(returncode=0, stderr="", stdout=json.dumps(data))

    monkeypatch.setattr(image_cli, "executable", lambda provider: [provider])
    monkeypatch.setattr(image_cli.subprocess, "run", fake)
    for key in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.setenv(key, "unused")
    assert (
        ai.shorten("Claude", "opus", [], {}, {})["model"] == "Claude · claude-opus-test"
    )
    reply = ai.shorten("Codex", "demo", [], {}, {})
    assert reply["data"] == OUTPUT
    assert reply["model"] == "Codex · demo-resolved"
    for key in ("other", "", "--anything"):
        with pytest.raises(image_cli.CliFailure, match="invalid_output"):
            ai.shorten("Codex", key, [], {}, {})
    assert len(calls) == 3


@pytest.mark.parametrize(
    "category", ["login", "missing_cli", "timeout", "invalid_output", "quota"]
)
def test_one_attempt_no_fallback(category, monkeypatch):
    calls = []

    def fake(*args, **kwargs):
        calls.append(kwargs["model"])
        if category == "timeout":
            raise subprocess.TimeoutExpired("stub", 120)
        if category == "missing_cli":
            raise FileNotFoundError
        if category == "invalid_output":
            return {}, {}, ""
        return (
            None,
            None,
            {"login": "not logged in", "quota": "rate_limit_error"}[category],
        )

    monkeypatch.setattr(image_cli, "claude", fake)
    with pytest.raises(image_cli.CliFailure) as exc:
        ai.shorten("Claude", "sonnet", [], {}, {})
    assert exc.value.category == category
    assert calls == ["sonnet"]


def test_id_matching_and_official_checks(monkeypatch):
    rows = [
        dict(key=str(i), name="同名", condition=str(i), table="t", header="里程")
        for i in range(1, 4)
    ]
    monkeypatch.setattr(ai, "reward_choices", lambda note: rows)
    draft = Settings(
        reward_edits={"3": {"name": "已修改"}}, formats={"t": ["滿", "次"]}
    )
    official, rewards = ai.material(
        {"reward_sources": {"a": {"text": "3/15 15:30 共 12 次"}}},
        draft,
        ["3", "1", "stale"],
    )
    assert set(rewards) == {"1", "3"}
    assert rewards["3"]["official_name"] == "同名"
    assert rewards["3"]["name"] == "已修改"
    assert rewards["3"]["condition"] == "滿3次"
    assert ai.numbers(official[0]) == {"3/15", "15:30", "12"}

    def run(*args, **kw):
        return {**OUTPUT, "rewards": {"1": {"name": "甲", "condition": ""}}}, {}, ""

    monkeypatch.setattr(image_cli, "claude", run)
    with pytest.raises(image_cli.CliFailure, match="invalid_output"):
        ai.shorten("Claude", "sonnet", official, {}, rewards)


@pytest.mark.database
def test_shortening_releases_connection_and_never_saves(client, monkeypatch):
    web, conn, app = client
    aid, _, route = chosen(conn)
    path = route + "/shorten"
    body = dict(
        provider="Claude",
        model="sonnet",
        settings=json.dumps({"requirements": ["修改中"]}),
    )
    connected = False

    @contextmanager
    def connection(_):
        nonlocal connected
        connected = True
        try:
            yield conn
        finally:
            connected = False

    def fake(img, cwd, schema, prompt, **kw):
        assert not connected and ai.busy.locked()
        payload = json.loads(prompt.splitlines()[-1])
        assert payload["official"] and payload["fields"]["requirements"] == ["修改中"]
        assert payload["rewards"] == {}
        return OUTPUT, {"models": ["claude-sonnet-test"]}, ""

    monkeypatch.setattr(
        app.state,
        "database",
        SimpleNamespace(engine=SimpleNamespace(connect=lambda: connection(None))),
    )
    monkeypatch.setattr(image_cli, "claude", fake)
    before = version_history(conn, aid)
    with ai.busy:
        assert web.post(path, data=body).status_code == 409
    assert web.post(path, data=body).json()["data"] == OUTPUT
    assert not ai.busy.locked()
    assert version_history(conn, aid) == before
    app.state.read_only = True
    assert 'id="short-run"' not in web.get(route).text
    assert web.post(path, data=body).status_code == 403
