"""Run pytest with durable worker timings and maple_test schema inventories."""

import argparse
import json
import os
import subprocess
import sys
import time
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

import pytest

from app.config import ROOT, Settings, postgres_url
from app.db import create_database

RESULTS_ENV = "MAPLE_PYTEST_RESULTS_DIR"
BASELINE_ENV = "MAPLE_PYTEST_BASELINE"


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def baseline_ids(path):
    with Path(path).open(encoding="utf-8") as source:
        for line in source:
            event = json.loads(line)
            if event["kind"] == "collection":
                return event["nodeids"]
    raise ValueError("Baseline has no collection record")


class Metrics:
    def __init__(self, config):
        self.worker = getattr(config, "workerinput", {}).get("workerid", "master")
        self.config = config
        self.stream = (
            Path(os.environ[RESULTS_ENV]) / f"{self.worker}-events.jsonl"
        ).open("x", encoding="utf-8", buffering=1)

    def write(self, **event):
        self.stream.write(json.dumps({"worker": self.worker, **event}) + "\n")

    def pytest_collection_finish(self, session):
        nodeids = [item.nodeid for item in session.items]
        self.write(kind="collection", nodeids=nodeids)
        if path := os.environ.get(BASELINE_ENV):
            expected = baseline_ids(path)
            if self.config.getoption("--reverse"):
                expected.reverse()
            assert nodeids == expected, "Collection differs from the frozen baseline"

    @pytest.hookimpl(hookwrapper=True)
    def pytest_fixture_setup(self, fixturedef, request):
        started = time.perf_counter()
        outcome = yield
        schema = None
        if fixturedef.argname in {"_node_import_template", "_summary_template"}:
            if outcome.excinfo is None:
                conn = outcome.get_result()[0]
                schema = conn.get_execution_options()["schema_translate_map"][None]
        self.write(
            kind="fixture",
            name=fixturedef.argname,
            scope=fixturedef.scope,
            nodeid=request.node.nodeid,
            duration=time.perf_counter() - started,
            schema=schema,
        )

    def pytest_runtest_logreport(self, report):
        self.write(
            kind="phase",
            nodeid=report.nodeid,
            phase=report.when,
            outcome=report.outcome,
            duration=report.duration,
        )

    def pytest_sessionfinish(self, session, exitstatus):
        self.write(kind="finish", exit_code=int(exitstatus))
        self.stream.close()


def pytest_configure(config):
    if os.environ.get(RESULTS_ENV):
        config.pluginmanager.register(Metrics(config))


def inventory():
    from sqlalchemy import text

    settings = Settings(maple_py_database_url=None)
    database = create_database(
        postgres_url(settings.maple_test_database_url, "maple_test")
    )
    try:
        with database.engine.connect() as conn:
            assert conn.scalar(text("SELECT current_database()")) == "maple_test"
            return list(
                conn.scalars(
                    text(
                        "SELECT nspname FROM pg_namespace "
                        "WHERE nspname LIKE 'py_test_%' ORDER BY nspname"
                    )
                )
            )
    finally:
        database.close()


def summarize(folder):
    paths = sorted(folder.glob("gw*-events.jsonl"))
    if not paths:
        paths = [folder / "master-events.jsonl"]
    phases, fixtures, counts, files = Counter(), Counter(), Counter(), Counter()
    reports, calls, collections, schemas = [], [], {}, {}
    for path in paths:
        with path.open(encoding="utf-8") as source:
            for line in source:
                event = json.loads(line)
                if event["kind"] == "collection":
                    collections[event["worker"]] = len(event["nodeids"])
                elif event["kind"] == "phase":
                    phases[event["phase"]] += event["duration"]
                    files[event["nodeid"].split("::")[0]] += event["duration"]
                    reports.append(event)
                    if event["phase"] == "call":
                        calls.append(event["nodeid"])
                elif event["kind"] == "fixture":
                    fixtures[event["name"]] += event["duration"]
                    counts[event["name"]] += 1
                    if event["schema"]:
                        schemas.setdefault(event["worker"], []).append(event["schema"])
    result = {
        "phases": phases,
        "fixtures": fixtures.most_common(),
        "fixture_counts": counts,
        "files": files.most_common(),
        "slowest": sorted(reports, key=lambda r: r["duration"], reverse=True)[:25],
        "collections": collections,
        "executed_count": len(calls),
        "unique_executed_count": len(set(calls)),
        "outcomes": Counter(f"{r['phase']}:{r['outcome']}" for r in reports),
        "template_schemas": schemas,
    }
    write_json(folder / "summary.json", result)
    return calls


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--baseline", type=Path)
    args, pytest_args = parser.parse_known_args()
    folder = args.output.resolve()
    folder.mkdir(parents=True, exist_ok=False)
    # Install the same fail-closed database/subprocess guard as conftest.
    sys.path.insert(0, str(ROOT / "tests"))
    from subprocess_guard.database_guard import install

    install()
    state = {"pid": os.getpid(), "started": datetime.now(UTC).isoformat()}
    write_json(folder / "process.json", state)
    before = inventory()
    write_json(folder / "schemas-before.json", before)
    environment = {**os.environ, RESULTS_ENV: str(folder)}
    if args.baseline:
        environment[BASELINE_ENV] = str(args.baseline.resolve())
    else:
        environment.pop(BASELINE_ENV, None)
    command = [
        sys.executable,
        "-m",
        "pytest",
        "-p",
        "maintenance.pytest_runner",
        *pytest_args,
    ]
    started = time.perf_counter()
    with (folder / "pytest.log").open("x", encoding="utf-8") as output:
        process = subprocess.Popen(
            command, cwd=ROOT, env=environment, stdout=output, stderr=subprocess.STDOUT
        )
        state.update(pytest_pid=process.pid, command=command)
        write_json(folder / "process.json", state)
        exit_code = process.wait()
    elapsed = time.perf_counter() - started
    after = inventory()
    write_json(folder / "schemas-after.json", after)
    calls = summarize(folder)
    if (
        args.baseline
        and "--collect-only" not in pytest_args
        and sorted(calls) != sorted(baseline_ids(args.baseline))
    ):
        exit_code = exit_code or 1
    if after != before:
        exit_code = exit_code or 1
    result = {
        **state,
        "finished": datetime.now(UTC).isoformat(),
        "exit_code": exit_code,
        "elapsed_seconds": elapsed,
        "new_schemas": sorted(set(after) - set(before)),
        "removed_schemas": sorted(set(before) - set(after)),
    }
    write_json(folder / "result.json", result)
    print(json.dumps(result, ensure_ascii=False))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
