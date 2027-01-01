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


def fake_copy(monkeypatch, reply, fields=None, rewards=None):
    def run(img, cwd, schema, prompt, **kwargs):
        sent = json.loads(prompt.splitlines()[-1])["fields"]
        assert isinstance(sent["extra"], str)
        assert isinstance(sent["extra_title"], str)
        return {**OUTPUT, **reply}, {}, ""

    monkeypatch.setattr(image_cli, "claude", run)
    return ai.shorten("Claude", "sonnet", [], fields or {}, rewards or {})["data"]


def test_daily_offer_limits(monkeypatch):
    fields = {
        "offers": {"2032-03-04": ["星砂合成費減半", "燈塔挑戰次數增加 4 次"]},
        "common": ["紙船可免費搭乘 3 次"],
        "limits": [],
    }
    repeats = ["星砂合成費減半", "燈塔挑戰+4次", "每週紙船免費3次"]
    assert fake_copy(monkeypatch, {"limits": repeats}, fields)["limits"] == []
    rules = ["燈塔每日限進入8次", "紙船需持票", "每人限兌換4次"]
    result = fake_copy(monkeypatch, {"limits": [*repeats, *rules]}, fields)
    assert result["limits"] == rules
    mixed = fake_copy(monkeypatch, {"limits": ["燈塔挑戰+4次，需持票"]}, fields)
    assert mixed["limits"] == ["需持票"]
    fields["limits"] = ["星砂合成費減半", "請預留空位"]
    result = fake_copy(monkeypatch, {"limits": repeats}, fields)
    assert result["limits"] == fields["limits"]
    assert fake_copy(monkeypatch, {"limits": repeats})["limits"] == repeats


@pytest.mark.parametrize("offers", [{}, {"2032-05-06": ["布料染色免費"]}])
def test_s1_existing_limit(monkeypatch, offers):
    fields = {"offers": offers, "limits": ["每個角色每週最多可獲得6枚木章獲得限制"]}
    short = "每角色每週最多6枚木章"
    result = fake_copy(monkeypatch, {"limits": [short]}, fields)
    assert result["limits"] == [short]


def test_s1_shorten_again(monkeypatch):
    fields = {"common": ["布料染色免費"], "limits": []}
    first = "每個帳號每日限領5份花粉"
    fields["limits"] = fake_copy(monkeypatch, {"limits": [first]}, fields)["limits"]
    assert fields["limits"] == [first]
    shorter = "每帳號每日限領5份花粉"
    result = fake_copy(monkeypatch, {"limits": [shorter, "布料染色免費"]}, fields)
    assert result["limits"] == [shorter]


def test_s1_handwritten_limit_like_offer(monkeypatch):
    fields = {
        "common": ["織布機次數增加2次", "布料染色免費"],
        "limits": ["織布機額外增加2次", "兌換前需先卸下披風"],
    }
    reply = {"limits": ["織布機+2次", "布料染色免費", "兌換前卸下披風"]}
    result = fake_copy(monkeypatch, reply, fields)
    assert result["limits"] == ["織布機+2次", "兌換前卸下披風"]


def test_s1_combined_rules_and_omitted_draft(monkeypatch):
    fields = {
        "common": ["布料染色免費"],
        "limits": [
            "每個角色限領6枚木章",
            "每週每角色限領6枚木章",
            "每個帳號限領6枚木章",
        ],
    }
    reply = {"limits": ["每角色限領6枚木章，需先組隊"]}
    result = fake_copy(monkeypatch, reply, fields)
    assert result["limits"] == [*reply["limits"], *fields["limits"][1:]]


def test_exclude_admin_copy(monkeypatch):
    reply = dict(
        requirements=["滿30級", "未盡事宜依公告"],
        steps=["找守衛入場", "請洽客服"],
        limits=["每日限進場兩次", "主辦單位保留修改權", "入場券不可交易"],
        extra_title="注意事項",
        extra="不可抗力得取消\n異常取得的物品將回收",
        advice="請聯絡客服",
    )
    result = fake_copy(monkeypatch, reply)
    assert result == dict(
        OUTPUT,
        requirements=["滿30級"],
        steps=["找守衛入場"],
        limits=["每日限進場兩次", "入場券不可交易"],
    )
    manual = {"advice": "請聯絡客服"}
    assert fake_copy(monkeypatch, {"advice": ""}, manual)["advice"] == manual["advice"]
    rules = ["每次消耗一把鑰匙", "鑰匙無法丟棄"]
    result = fake_copy(
        monkeypatch,
        dict(
            limits=["滿30級", "3/17", *rules],
            requirements=["滿30級"],
            extra_title="規則",
            extra="依營運政策處理\n主辦方保留調整權",
            advice="未規定事項請看網站",
        ),
    )
    assert result["limits"] == rules
    assert result["extra_title"] == result["extra"] == result["advice"] == ""
    mixed = fake_copy(
        monkeypatch,
        dict(
            limits=["每週限領一次；主辦方有權變更內容"],
            extra="隊長先入場。聯絡客服查詢。",
            advice="未盡事項另行公告",
        ),
    )
    assert mixed["limits"] == ["每週限領一次"]
    assert mixed["extra"] == "隊長先入場"
    assert mixed["advice"] == ""


def test_unwrap_json_copy(monkeypatch):
    reply = dict(
        requirements=['["持有鑰匙"]'],
        steps=['"開門"'],
        limits=["[隊伍]最多四人"],
        extra_title='["路線"]',
        extra='["先往南","再往東"]',
        advice='{"note":"帶地圖"}',
        rewards={"1": {"name": '["[精製]指南針"]', "condition": '["抵達"]'}},
    )
    reward = dict(name="[精製]指南針", condition="抵達", shared=False)
    literal = '["東"]'
    preserved = fake_copy(monkeypatch, {"advice": literal}, {"advice": literal})
    assert preserved["advice"] == literal
    result = fake_copy(monkeypatch, reply, rewards={"1": reward})
    assert result == dict(
        requirements=["持有鑰匙"],
        steps=["開門"],
        limits=["[隊伍]最多四人"],
        extra_title="路線",
        extra="先往南\n再往東",
        advice="帶地圖",
        rewards={"1": {"name": "[精製]指南針", "condition": "抵達"}},
    )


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
