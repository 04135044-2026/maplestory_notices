"""Resume daily import/index trials using a fresh read-only production backup."""

import argparse
import json
import os
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import sqlalchemy as sa
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient

from app import models as m
from app.config import Settings
from app.db import Database
from app.discovery_worker import DiscoveryWorker
from app.main import create_app, search_connection
from app.notice_changes import recent_changes
from app.notice_schedule import NoticeSchedule
from app.official_http import Reply
from app.qa_index import index_plan
from app.qa_worker import QAWorker
from app.reward_class_rollout import rows_sha
from app.source_tracking import database_tracking
from app.vector_eval import isolated_database
from maintenance.calendar_range_trial import capture, read, write
from maintenance.calendar_rollout import inventory


class ReplayHTTP:
    """Only return frozen local sources, with one harmless snapshot change."""

    def __init__(self, data, now, selected, *, change_text=False):
        snapshots = {s["id"]: s for s in data["source_snapshots"]}
        notices = {n["id"]: n for n in data["notices"]}
        self.sources = {
            notices[r["notice_id"]]["url"]: (
                notices[r["notice_id"]],
                bytes(snapshots[r["snapshot_id"]]["html"]).decode("utf-8"),
            )
            for r in data["notice_registry"]
            if r["snapshot_id"] in snapshots
        }
        self.now, self.selected = now, selected
        self.calls = 0
        self.change_text = change_text
        sid = next(
            r["snapshot_id"]
            for r in data["notice_registry"]
            if r["notice_id"] == selected["id"]
        )
        self.owned_text = [
            b["text"] for b in data["original_blocks"] if b["snapshot_id"] == sid
        ]

    def request(self, method, url, **kwargs):
        self.calls += 1
        path = urlsplit(url)
        if method == "GET" and path.hostname == "maplestory.beanfun.com":
            return Reply(
                200,
                b'<input name="__RequestVerificationToken" value="trial">',
                [("Set-Cookie", "trial=1")],
            )
        if method == "POST" and path.path == "/main":
            value = {
                "table": [
                    {
                        "bullentinId": 1,
                        "title": self.selected["title"],
                        "urlLink": self.selected["url"],
                        "startDate": self.now.strftime("%Y/%m/%d"),
                    }
                ],
                "systemTable": {"totalPage": 1},
            }
        else:
            source_url = (
                "https://maplestory.beanfun.com/bulletin?bid="
                + parse_qs(kwargs["data"].decode())["Bid"][0]
                if method == "POST"
                else url
            )
            notice, html = self.sources[source_url]
            if notice["id"] == self.selected["id"]:
                if self.change_text:
                    soup = BeautifulSoup(html, "html5lib")
                    paragraph = next(
                        p
                        for p in soup.select("p")
                        if len(p.get_text(strip=True)) > 8
                        and any(
                            p.get_text(strip=True) in text for text in self.owned_text
                        )
                    )
                    paragraph.append("（本機索引試跑，僅存在測試複本）")
                    html = str(soup)
                else:
                    html += "<!-- issue 66 source replay -->"
            if method == "GET":
                return Reply(200, html.encode(), [])
            prefix, suffix = '<article class="bulletin_main">', "</article>"
            if html.startswith(prefix) and html.endswith(suffix):
                html = html[len(prefix) : -len(suffix)]
            value = {
                "table": {
                    "title": notice["title"],
                    "content": html,
                    "startDate": self.now.strftime("%Y/%m/%d"),
                }
            }
        return Reply(200, json.dumps({"data": {"myDataSet": value}}).encode(), [])


def trial(output, *, change_text=False):
    output.mkdir(parents=True, exist_ok=True)
    state_path = output / "state.json"
    if state_path.exists() and read(state_path)["phase"] == "complete":
        if read(state_path).get("change_text", False) != change_text:
            raise ValueError("Completed trial source replay mode differs")
        return read(output / "result.json")
    manifest, data = capture(output)
    state = (
        read(state_path)
        if state_path.exists()
        else {
            "schema": "py_test_" + uuid4().hex,
            "backup_sha256": manifest["sha256"],
            "now": (
                datetime.fromisoformat(manifest["captured_at"]) + timedelta(days=3)
            ).isoformat(),
            "phase": "restore",
            "change_text": change_text,
        }
    )
    if state["backup_sha256"] != manifest["sha256"]:
        raise ValueError("Checkpoint backup differs")
    if state.get("change_text", False) != change_text:
        raise ValueError("Checkpoint source replay mode differs")
    state["pid"] = os.getpid()
    write(state_path, state)
    target = isolated_database(state["schema"])
    tables = m.metadata.sorted_tables
    try:
        if state["phase"] == "cleanup":
            with target.engine.begin() as conn:
                conn.execute(
                    sa.schema.DropSchema(state["schema"], cascade=True, if_exists=True)
                )
            state["phase"] = "complete"
            write(state_path, state)
            return read(output / "result.json")
        with target.engine.begin() as conn:
            exists = conn.scalar(
                sa.text("SELECT to_regnamespace(:schema)"), {"schema": state["schema"]}
            )
            if not exists:
                conn.execute(sa.schema.CreateSchema(state["schema"]))
                m.metadata.create_all(conn)
                for table in tables:
                    rows = data[table.name]
                    for offset in range(0, len(rows), 100):
                        conn.execute(table.insert(), rows[offset : offset + 100])
                    for column in table.c:
                        if column.identity is not None:
                            maximum = conn.scalar(sa.select(sa.func.max(column))) or 0
                            conn.execute(
                                sa.text(
                                    "SELECT setval("
                                    "pg_get_serial_sequence(:table, :column), "
                                    ":value, :called)"
                                ),
                                {
                                    "table": f"{state['schema']}.{table.name}",
                                    "column": column.name,
                                    "value": max(1, maximum),
                                    "called": maximum > 0,
                                },
                            )
            if (
                state["phase"] == "restore"
                and inventory(conn, tables) != manifest["tables"]
            ):
                raise ValueError("Restored tables differ from backup")
        now = [datetime.fromisoformat(state["now"])]
        manual = {
            r["notice_id"]
            for r in data["split_versions"] + data["imported_split_reviews"]
        }
        sources = {s["id"]: s for s in data["source_snapshots"]}
        registry = {r["notice_id"]: r for r in data["notice_registry"]}
        rules = {
            r["notice_id"]: r["rule_version"] for r in data["notice_rule_versions"]
        }
        rules.update(
            {r["notice_id"]: r["to_version"] for r in data["notice_rule_upgrades"]}
        )
        with target.engine.connect() as conn:
            _, tracking = database_tracking(conn, now[0])
        candidates = [
            n
            for n in data["notices"]
            if n["kind"] == "version"
            and urlsplit(n["url"]).hostname != "maplestory.beanfun.com"
            and n["id"] not in manual
            and registry.get(n["id"], {}).get("snapshot_id") in sources
            and any(a["notice_id"] == n["id"] for a in data["activities"])
            and any(a["track"] for a in tracking.get(n["url"], []))
            and (not change_text or rules.get(n["id"]) == "v2")
            and (
                not change_text
                or not any(
                    a["id"].startswith("agent-")
                    for a in data["activities"]
                    if a["notice_id"] == n["id"]
                )
            )
        ]
        selected = min(
            candidates,
            key=lambda n: len(sources[registry[n["id"]]["snapshot_id"]]["html"]),
        )
        http = ReplayHTTP(data, now[0], selected, change_text=change_text)
        worker = DiscoveryWorker(
            target.engine, http, clock=lambda: now[0], autostart=False
        )
        schedule = NoticeSchedule(
            target.engine,
            http,
            worker,
            check_time="00:00",
            clock=lambda: now[0],
            autostart=False,
        )
        schedule.ready_at = now[0] - timedelta(minutes=5)
        if state["phase"] == "restore":
            state["phase"] = "import"
            write(state_path, state)
        if state["phase"] == "import":
            # Durable run history prevents a duplicate after interruption.
            schedule.run_once()
            while worker.run_once():
                with target.engine.connect() as conn:
                    remaining = conn.scalar(
                        sa.select(sa.func.count())
                        .select_from(m.notice_jobs)
                        .where(m.notice_jobs.c.state == "pending")
                    )
                write(
                    output / "import-progress.json",
                    {"remaining": remaining, "http_calls": http.calls},
                )
            state["phase"] = "index"
            write(state_path, state)
        qa = QAWorker(
            target.engine,
            Settings().qa_embedding_revision,
            clock=lambda: now[0],
            autostart=False,
        )
        if state["phase"] == "index":
            while True:
                with target.engine.connect() as conn:
                    plan = index_plan(conn, qa.revision)
                    if "missing_before_index" not in state:
                        state["missing_before_index"] = plan["new"]
                        write(state_path, state)
                    if change_text:
                        assert state["missing_before_index"] > 0
                    write(
                        output / "index-progress.json",
                        {k: v for k, v in plan.items() if k != "pending"},
                    )
                if not plan["new"]:
                    break
                if not qa.indexer.run_once():
                    raise ValueError("Index trial paused: " + str(qa.indexer.error))
                now[0] += timedelta(seconds=5)
            state["phase"] = "verify"
            write(state_path, state)
        with target.engine.connect() as conn:
            after = inventory(conn, tables)
            protected = [
                m.correction_versions,
                m.watches,
                m.watch_sources,
                m.split_versions,
                m.imported_split_reviews,
                m.infographic_versions,
                m.calendar_exports,
                m.model_calls,
                m.qa_questions,
                m.qa_daily_usage,
            ]
            assert all(after[t.name] == manifest["tables"][t.name] for t in protected)
            for table in (m.rewards, m.retrieval_vectors):
                current = {
                    r["id"]: rows_sha([r])
                    for r in conn.execute(sa.select(table)).mappings()
                }
                assert all(
                    current.get(r["id"]) == rows_sha([r]) for r in data[table.name]
                )
            assert (
                after["activities"]["count"]
                == manifest["tables"]["activities"]["count"]
            )
            assert index_plan(conn, qa.revision)["new"] == 0
            assert (
                conn.scalar(
                    sa.select(m.notice_registry.c.snapshot_id).where(
                        m.notice_registry.c.notice_id == selected["id"]
                    )
                )
                != registry[selected["id"]]["snapshot_id"]
            )
            view = recent_changes(conn, now[0])
            assert selected["id"] in {r["notice_id"] for r in view["entries"]}
            app = create_app(
                Settings(_env_file=None), database=Database(), clock=lambda: now[0]
            )
            app.state.notice_schedule = schedule
            app.dependency_overrides[search_connection] = lambda: conn
            baseline = inventory(conn, tables)
            with TestClient(app) as client:
                for path in ("/discover", "/qa"):
                    assert client.get(path).status_code == 200
            assert inventory(conn, tables) == baseline
            result = {
                "source_read_only": True,
                "backup_sha256": manifest["sha256"],
                "schema": state["schema"],
                "selected_notice": selected["id"],
                "fake_http_calls": http.calls,
                "activities_before": manifest["tables"]["activities"]["count"],
                "activities_after": after["activities"]["count"],
                "rewards_before": manifest["tables"]["rewards"]["count"],
                "rewards_after": after["rewards"]["count"],
                "existing_rewards_and_vectors_unchanged": True,
                "protected_tables": [t.name for t in protected],
                "missing_vectors": 0,
                "missing_before_index": state.get("missing_before_index", 0),
                "vectors_before": manifest["tables"]["retrieval_vectors"]["count"],
                "vectors_after": after["retrieval_vectors"]["count"],
                "changed_text": change_text,
                "get_all_tables_unchanged": True,
                "after": after,
            }
            write(output / "result.json", result)
        state["phase"] = "cleanup"
        write(state_path, state)
        with target.engine.begin() as conn:
            conn.execute(
                sa.schema.DropSchema(state["schema"], cascade=True, if_exists=True)
            )
        state["phase"] = "complete"
        write(state_path, state)
        return result
    finally:
        target.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--change-text", action="store_true")
    args = parser.parse_args()
    result = trial(args.output, change_text=args.change_text)
    print(
        json.dumps(
            {k: v for k, v in result.items() if k != "after"}, ensure_ascii=False
        )
    )
