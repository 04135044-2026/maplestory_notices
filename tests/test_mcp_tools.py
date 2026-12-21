"""Stage 1 protocol, projections and PostgreSQL safety checks."""

import asyncio
import json
from datetime import datetime

import pytest
import sqlalchemy as sa
from mcp import Client

from app import mcp_data as data
from app.mcp_server import create_server, readonly_engine
from app.notes import activity_note
from app.periods import FIXED_NOW, TAIPEI
from app.search import search_catalog


def test_protocol_and_recovery(monkeypatch, caplog):
    attempts = []

    def fail():
        attempts.append(1)
        raise RuntimeError("postgresql://user:secret-password@localhost/db")

    server = create_server(engine_factory=fail)

    async def run():
        async with Client(server) as client:
            tools = await client.list_tools()
            assert {t.name for t in tools.tools} == {
                "search_activities",
                "get_activity",
                "list_deadlines",
            }
            assert all(
                t.annotations.read_only_hint and t.annotations.open_world_hint is False
                for t in tools.tools
            )
            for name, args in [
                ("search_activities", {}),
                ("get_activity", {"activity_id": "missing"}),
                ("list_deadlines", {}),
            ]:
                result = await client.call_tool(name, args)
                assert result.is_error
                assert "secret-password" not in str(result)
            for name, args in [
                ("search_activities", {"query": "x" * 501}),
                ("list_deadlines", {"days": 0}),
                ("get_activity", {"activity_id": ""}),
            ]:
                assert (await client.call_tool(name, args)).is_error

    asyncio.run(run())
    assert len(attempts) == 3
    assert "secret-password" not in caplog.text


def test_database_readonly_and_outputs(_summary_template, test_database):
    conn, _, schema = _summary_template
    engine = readonly_engine(test_database.engine.url)

    @sa.event.listens_for(engine, "connect")
    def path(dbapi, record):
        with dbapi.cursor() as cursor:
            cursor.execute(sa.text("SELECT 1").text)
            cursor.execute('SET search_path TO "' + schema + '"')
        dbapi.commit()

    try:
        with engine.connect() as ro:
            assert ro.scalar(sa.text("SHOW default_transaction_read_only")) == "on"
            with pytest.raises(sa.exc.DBAPIError):
                ro.execute(
                    sa.text(
                        "INSERT INTO notices (id, url, title, kind) "
                        "VALUES ('no', 'no', 'no', 'version')"
                    )
                )
            ro.rollback()
            tables = sa.inspect(ro).get_table_names(schema=schema)

            def counts():
                return {
                    t: ro.scalar(sa.text(f'SELECT count(*) FROM "{schema}"."{t}"'))
                    for t in tables
                }

            before = counts()
            assert before["activities"] > 0
            website = search_catalog(ro, now=FIXED_NOW, include_watches=False)
            activity = website[0]["activity_id"]
            note = activity_note(ro, activity, now=FIXED_NOW)
            projected = data.get_activity(ro, activity, now=FIXED_NOW)
            assert projected["state"] == note["state"]
            assert projected["periods"] == note["periods"]
            search = data.search_activities(ro, now=FIXED_NOW)
            assert search["activities"]
            data.search_activities(ro, "每週", now=FIXED_NOW)
            data.list_deadlines(ro, now=FIXED_NOW)
            attempts = []

            def recovering():
                attempts.append(1)
                if len(attempts) == 1:
                    raise OSError("database unavailable")
                return engine

            async def protocol():
                server = create_server(
                    engine_factory=recovering, clock=lambda: FIXED_NOW
                )
                async with Client(server) as client:
                    assert (await client.call_tool("search_activities", {})).is_error
                    for name, args in [
                        ("search_activities", {}),
                        ("get_activity", {"activity_id": activity}),
                        ("list_deadlines", {}),
                    ]:
                        assert not (await client.call_tool(name, args)).is_error

            asyncio.run(protocol())
            assert counts() == before
            assert search_catalog(ro, now=FIXED_NOW, include_watches=False) == website
            assert activity_note(ro, activity, now=FIXED_NOW) == note
            with pytest.raises(ValueError, match="找不到"):
                data.get_activity(ro, "absent", now=FIXED_NOW)
    finally:
        engine.dispose()


def test_note_dedup_table_and_size():
    source = {
        "source_id": "s",
        "text": "raw",
        "structure": {
            "cells": [[{"text": "A", "rowspan": 2}, {"text": "B"}], [{"text": "C"}]]
        },
    }
    method = {
        "id": "m",
        "title": "Method",
        "state": "進行中",
        "periods": [],
        "facts": [
            {"label": "資格", "text": "fact", "evidences": [source], "manual": True}
        ],
        "originals": [source],
        "has_images": True,
    }
    note = {"id": "a", "methods": [method]}
    result = data.compact_note(note)
    assert len(result["originals"]) == 1
    assert result["originals"][0]["text"] == "A | B\nA | C"
    assert result["methods"][0]["facts"][0]["origin"] == "個人修正，非官方"
    method["facts"][0]["text"] *= 15000
    assert "message" in data.compact_note(note)
    assert len(json.dumps(data.compact_note(note, "m"))) > 12000


def test_deadline_precision_phases_and_scope(monkeypatch):
    now = datetime(2026, 12, 21, 15, tzinfo=TAIPEI)

    def point(d):
        return {"date": "2026-12-" + str(d), "exact": None}

    participation = {
        "end": point(21),
        "phases": [{"end": point(21)}, {"end": point(23)}],
    }
    base = {"participation": participation, "claim": {"end": point(25)}}
    timelines = {
        ("a", None): base,
        ("a", "m"): {**base, "claim": {"end": point(22)}},
        ("p", None): {"participation": {"permanent": True}},
    }
    a = {
        "activity_id": "a",
        "activity_title": "A",
        "method_id": None,
        "method_title": None,
        "state": "尚未開始",
        "announcement_period": {"end": point(30)},
    }
    a["overview_methods"] = [{**a, "method_id": "m", "method_title": "M"}]
    monkeypatch.setattr(data, "database_timelines", lambda c: timelines)
    monkeypatch.setattr(
        data,
        "search_catalog",
        lambda *a_, **k: [
            a,
            {**a, "activity_id": "p", "overview_methods": []},
            {**a, "activity_id": "u", "state": "時間待確認", "overview_methods": []},
        ],
    )
    result = data.list_deadlines(None, now=now)
    assert [r["date"] for r in result["deadlines"]] == [
        "2026-12-21",
        "2026-12-22",
        "2026-12-23",
        "2026-12-25",
    ]
    assert all(r["time_note"] == "時刻未載明" for r in result["deadlines"])
    assert result["permanent_count"] == 1
    assert result["unknown"] == [{"id": "u", "title": "A"}]


def test_search_limits_and_empty_query(monkeypatch):
    def row(i, reward=None, state="進行中"):
        return {
            "activity_id": str(i),
            "state": state,
            "reward": reward,
            "method_id": "m",
            "method_title": "M",
            "source_title": "Notice",
        }

    rows = (
        [row(i) for i in range(25)]
        + [row(0, {"name": str(i)}) for i in range(25)]
        + [row(26, state="已結束")]
    )
    monkeypatch.setattr(data, "search_catalog", lambda *a, **k: rows)
    monkeypatch.setattr(
        data,
        "activity_note",
        lambda c, aid, **k: {
            "title": aid,
            "periods": [],
            "official_url": "https://example.test/",
        },
    )
    monkeypatch.setattr(data, "evidence", lambda *a, **k: [])
    now = FIXED_NOW
    empty = data.search_activities(None, include_ended=True, now=now)
    assert len(empty["activities"]) == 25
    assert all("matches" not in a for a in empty["activities"])
    query = data.search_activities(None, "test", now=now)
    assert len(query["activities"]) == 20
    assert query["omitted_activities"] == 5
    assert query["activities"][0]["omitted_rewards"] == 5
    assert query["ended_count"] == 1
