"""Prepare or apply the frozen issue 49 rollout; never call a model."""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

import psutil
import sqlalchemy as sa
from alembic import command
from alembic.config import Config

from app import model_call_import as call_import
from app import models as m
from app.config import ROOT, Settings, postgres_url
from app.db import create_database
from app.notice_jobs import write_lock
from app.notice_rules import effective_rule
from app.reward_class_cli import GOLD_SHA256, digest, read_batches, write
from app.reward_class_store import apply_models, unclassified_candidates
from app.reward_classes import FINE_CLASSES
from app.reward_classify import candidates
from app.reward_table_backfill import backfill
from app.reward_table_backfill import plan as backfill_plan
from app.search_terms import normalize_name
from app.site_start import PORT, website_process
from app.term_store import load_terms

LABELS_SHA = "ac0e2c63a048864b668040a0579a75b9c3719a8024fb83d5b02aa2a5325aea38"
# The completed rollout remains bound to its reviewed v2 artifacts.
ROLLOUT_PRINCIPLES_SHA256 = (
    "1097eca309b035d499d9157a5ad652e6182a0fb63e3d1b7d87a6beef16a876d2"
)
ROLLOUT_PROMPT_SHA256 = (
    "b038aeb7adeaeceba06079b6283be31f8ee66732fe2b478fafb4edff1ed93f56"
)
ROLLOUT_PROMPT_VERSION = "reward-class-v2-b038aeb7adea"
BASE = ROOT / ".scratch/python-rewrite"
HEAD = "0024_reward_class_jobs"
OLD = "0022_search_terms"
TOKEN_FIELDS = ("input_tokens", "output_tokens", "total_tokens", "reasoning_tokens")
SOURCE_TABLES = (
    "notices",
    "source_snapshots",
    "original_blocks",
    "activities",
    "activity_versions",
    "methods",
    "method_versions",
    "activity_blocks",
    "method_blocks",
    "rewards",
    "periods",
    "notice_rule_versions",
    "notice_rule_upgrades",
    "split_versions",
    "imported_split_reviews",
    "search_category_terms",
)


class RolloutError(ValueError):
    """An operator-readable precondition failure containing no database payload."""


class SiteStopTimeout(RolloutError):
    """Keep the last listener/process observation in the failed checkpoint."""

    def __init__(self, diagnostics):
        super().__init__("Website shutdown timed out; inspect stop_diagnostics")
        self.diagnostics = diagnostics


def require(condition, message):
    if not condition:
        raise RolloutError(message)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def rows_sha(rows):
    encoded = [
        json.dumps(dict(r), ensure_ascii=False, sort_keys=True, default=str)
        for r in rows
    ]
    return sha(json.dumps(sorted(encoded), ensure_ascii=False).encode())


def load_artifacts(artifacts):
    for name, expected in (
        ("reward-classes-gold.jsonl", GOLD_SHA256),
        ("reward-classes-principles-v2.md", ROLLOUT_PRINCIPLES_SHA256),
    ):
        require(
            sha((ROOT / "eval" / name).read_bytes()) == expected,
            "Frozen evaluation file differs: " + name,
        )
    manifest = json.loads((artifacts / "all/manifest.json").read_text(encoding="utf-8"))
    inputs = candidates(
        json.loads((artifacts / "candidates.json").read_text(encoding="utf-8"))
    )
    require(
        manifest["prompt_sha256"] == ROLLOUT_PROMPT_SHA256
        and manifest["prompt_version"] == ROLLOUT_PROMPT_VERSION
        and manifest["principles_sha256"] == ROLLOUT_PRINCIPLES_SHA256
        and manifest["input_sha256"] == digest(inputs),
        "Classification identity differs",
    )
    batches = read_batches(artifacts / "all/batches.jsonl")
    require(
        set(batches) == set(range(25)), "Expected 25 completed classification batches"
    )
    labels = [r for batch in batches.values() for r in batch["labels"]]
    require(digest(labels) == LABELS_SHA, "Reviewed classification labels differ")
    require(
        len(labels) == len(inputs)
        and {normalize_name(r["name"]) for r in labels} == {r["id"] for r in inputs},
        "Classification names differ",
    )
    runs = [(artifacts / name, "獎勵分類") for name in ("dev", "dev-v2", "test", "all")]
    calls = []
    for path, purpose in runs:
        require(
            not (path / "recording-error.json").exists(),
            "Unresolved attempt recording error",
        )
        records, invalid = call_import.read_run(path, purpose)
        require(not invalid, "Invalid saved model attempts")
        calls.extend(records)
    require(
        len(calls) == 33 and sum(r["total_tokens"] or 0 for r in calls) == 124469,
        "Expected 33 calls / 124469 tokens",
    )
    return batches, runs, calls


def fingerprint(connection, *, schema=None):
    version = sa.Table(
        "alembic_version",
        sa.MetaData(),
        sa.Column("version_num", sa.Text),
        schema=schema,
    )
    tables = {}
    for name in SOURCE_TABLES:
        rows = connection.execute(sa.select(m.metadata.tables[name])).mappings().all()
        tables[name] = dict(count=len(rows), sha256=rows_sha(rows))
    terms = [
        dict(r)
        for r in connection.execute(
            sa.select(
                m.search_category_terms.c.term,
                m.search_category_terms.c.category,
                m.search_category_terms.c.enabled,
            ).order_by(m.search_category_terms.c.term)
        ).mappings()
    ]
    return dict(
        revision=connection.scalar(sa.select(version.c.version_num)),
        tables=tables,
        category_terms=terms,
    )


def artifact_identity(batches, calls):
    labels = [r for batch in batches.values() for r in batch["labels"]]
    return dict(
        labels_sha256=digest(labels),
        prompt_sha256=ROLLOUT_PROMPT_SHA256,
        calls_sha256=rows_sha(calls),
        calls=len(calls),
        tokens={f: sum(r[f] or 0 for r in calls) for f in TOKEN_FIELDS},
    )


def make_plan(connection, batches, calls, *, database, schema=None):
    before = fingerprint(connection, schema=schema)
    require(before["revision"] == OLD, "Planning requires revision " + OLD)
    require(
        all(r["category"] in FINE_CLASSES for r in before["category_terms"]),
        "Unmapped category terms; maintainer decision required",
    )
    report, _, _, additions = backfill_plan(connection)
    all_rewards = {
        r["id"]: dict(r) for r in connection.execute(sa.select(m.rewards)).mappings()
    }
    all_rewards.update({r["id"]: r for r in additions.values()})
    labels = {
        normalize_name(r["name"]): r
        for batch in batches.values()
        for r in batch["labels"]
    }
    current = candidates(report["candidates"])
    current_keys = {r["id"] for r in current}
    new_names = [r for r in current if r["id"] not in labels]
    terms = load_terms(connection)
    pending = [
        r["id"] for r in new_names if terms.classify(r["name"])["source"] == "舊規則"
    ]
    plan = dict(
        format_version=1,
        created_at=datetime.now(UTC).isoformat(),
        database=database,
        schema=schema,
        fingerprint=before,
        artifacts=artifact_identity(batches, calls),
        rewards_before=before["tables"]["rewards"]["count"],
        new_rewards=len(additions),
        rewards_after=len(all_rewards),
        rewards_after_sha256=rows_sha(all_rewards.values()),
        current_names=len(current),
        reviewed_classes=len(labels),
        reviewed_names_present=len(current_keys & labels.keys()),
        reviewed_names_absent=[
            dict(id=k, name=labels[k]["name"])
            for k in sorted(labels.keys() - current_keys)
        ],
        reviewed_names_absent_count=len(labels.keys() - current_keys),
        new_names=new_names,
        new_names_count=len(new_names),
        unclassified_names=sorted(pending),
        unclassified_count=len(pending),
        node_manual_splits=split_plan(connection, additions),
        backfill={k: v for k, v in report.items() if k != "candidates"},
    )
    plan["plan_sha256"] = digest(plan)
    return plan


def read_plan(path, batches, calls, *, database, schema):
    plan = json.loads(path.read_text(encoding="utf-8"))
    require(
        plan.get("plan_sha256")
        == digest({k: v for k, v in plan.items() if k != "plan_sha256"}),
        "Plan checksum differs; regenerate and request approval",
    )
    require(
        plan.get("format_version") == 1
        and plan.get("database") == database
        and plan.get("schema") == schema,
        "Plan targets another database or schema",
    )
    require(
        plan.get("artifacts") == artifact_identity(batches, calls),
        "Plan classification artifacts differ",
    )
    return plan


def verify_plan(connection, plan, *, migrated=False):
    actual = fingerprint(connection, schema=plan["schema"])
    if migrated:
        require(actual["revision"] == HEAD, "Migration revision differs")
        actual["revision"] = plan["fingerprint"]["revision"]
    require(
        actual == plan["fingerprint"],
        "Database fingerprint differs from plan; regenerate plan for approval",
    )


@contextmanager
def transaction(database, schema, *, readonly=False):
    with database.engine.connect() as connection:
        if readonly:
            connection = connection.execution_options(isolation_level="REPEATABLE READ")
        if schema:
            connection = connection.execution_options(
                schema_translate_map={None: schema}
            )
        with connection.begin():
            if readonly:
                connection.exec_driver_sql("SET TRANSACTION READ ONLY")
            require(
                connection.scalar(sa.text("SELECT current_database()"))
                == database.engine.url.database,
                "Database mismatch",
            )
            yield connection


def node_splits(connection):
    notices = set(connection.scalars(sa.select(m.split_versions.c.notice_id)))
    notices.update(connection.scalars(sa.select(m.imported_split_reviews.c.notice_id)))
    result = []
    for row in connection.execute(
        sa.select(m.activities.c.id, m.activities.c.title, m.activities.c.notice_id)
        .join(m.notices, m.notices.c.id == m.activities.c.notice_id)
        .outerjoin(
            m.notice_rule_versions, m.notice_rule_versions.c.notice_id == m.notices.c.id
        )
        .where(
            m.activities.c.notice_id.in_(notices),
            effective_rule() == "node",
        )
    ).mappings():
        result.append(
            {
                **row,
                "rewards": connection.scalar(
                    sa.select(sa.func.count())
                    .select_from(m.rewards)
                    .where(m.rewards.c.activity_id == row["id"])
                ),
            }
        )
    return sorted(result, key=lambda r: r["id"])


def split_plan(connection, additions=None):
    if additions is None:
        _, _, _, additions = backfill_plan(connection)
    return [
        dict(
            r,
            rewards_before=r["rewards"],
            rewards_after=r["rewards"]
            + sum(v["activity_id"] == r["id"] for v in additions.values()),
        )
        for r in node_splits(connection)
    ]


def totals(connection):
    row = (
        connection.execute(
            sa.select(
                sa.func.count().label("count"),
                *[
                    sa.func.coalesce(sa.func.sum(m.model_calls.c[f]), 0).label(f)
                    for f in TOKEN_FIELDS
                ],
            )
        )
        .mappings()
        .one()
    )
    return {key: int(value) for key, value in row.items()}


def apply_data(connection, batches, runs, calls, plan):
    before_calls = totals(connection)
    node_before = node_splits(connection)
    imported_plan = call_import.import_runs(connection, runs)
    require(
        not imported_plan["invalid"]
        and imported_plan["new"] == len(calls)
        and imported_plan["existing"] == 0,
        "Model attempts already present or differ; inspect before retry",
    )
    report = backfill(connection, apply=True)
    require(
        report["new_rewards"] == plan["new_rewards"], "Backfill count differs from plan"
    )
    for batch in batches.values():
        apply_models(
            connection,
            batch["labels"],
            model=batch["trace"].get("actual_model") or "invalid",
            prompt_version=ROLLOUT_PROMPT_VERSION,
        )
    imported = call_import.import_runs(connection, runs, apply=True)
    after_calls = totals(connection)
    require(
        after_calls["count"] - before_calls["count"] == plan["artifacts"]["calls"],
        "Model call count delta differs",
    )
    for field in TOKEN_FIELDS:
        require(
            after_calls[field] - before_calls[field]
            == sum(r[field] or 0 for r in calls),
            "Model token delta differs: " + field,
        )
    rewards = connection.execute(sa.select(m.rewards)).mappings().all()
    require(
        len(rewards) == plan["rewards_after"]
        and rows_sha(rewards) == plan["rewards_after_sha256"],
        "Final reward count or checksum differs from plan",
    )
    stored = {
        r["normalized_name"]: dict(r)
        for r in connection.execute(sa.select(m.reward_class_models)).mappings()
    }
    require(
        len(stored) == plan["reviewed_classes"]
        and sorted(r["id"] for r in unclassified_candidates(connection))
        == plan["unclassified_names"],
        "Classification coverage differs",
    )
    for batch in batches.values():
        for label in batch["labels"]:
            require(
                all(
                    stored[normalize_name(label["name"])][k] == label[k]
                    for k in ("fine", "not_item", "uncertain")
                ),
                "Stored classification differs",
            )
    require(backfill(connection)["new_rewards"] == 0, "Backfill is not idempotent")
    node_after = {r["id"]: r for r in node_splits(connection)}
    node_report = [
        dict(
            r, rewards_before=r["rewards"], rewards_after=node_after[r["id"]]["rewards"]
        )
        for r in node_before
    ]
    require(
        node_report == plan["node_manual_splits"], "Node split counts differ from plan"
    )
    return dict(
        plan_sha256=plan["plan_sha256"],
        rewards_before=plan["rewards_before"],
        rewards_after=len(rewards),
        classes=len(stored),
        new_names_count=plan["new_names_count"],
        unclassified_count=plan["unclassified_count"],
        calls_before=before_calls,
        calls_after=after_calls,
        imported=imported,
        node_manual_splits=node_report,
        backfill={k: v for k, v in report.items() if k != "candidates"},
    )


def pg_tool(name):
    found = shutil.which(name)
    if found:
        return found
    paths = sorted(
        Path("C:/Program Files/PostgreSQL").glob("*/bin/" + name + ".exe"), reverse=True
    )
    require(bool(paths), "PostgreSQL backup tools are unavailable")
    return str(paths[0])


def backup(url, schema, output):
    archive = output / "before.dump"
    env = {
        **os.environ,
        "PGPASSWORD": url.password or "",
        "PGHOST": url.host or "localhost",
        "PGPORT": str(url.port or 5432),
        "PGUSER": url.username or "",
        "PGDATABASE": url.database,
    }
    args = [pg_tool("pg_dump"), "--format=custom", "--file", str(archive)]
    if schema:
        args.extend(["--schema", schema])
    with (output / "backup.log").open("w", encoding="utf-8") as log:
        subprocess.run(
            args,
            env=env,
            stdout=log,
            stderr=log,
            check=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        # Decode the entire archive, not merely its table of contents.
        subprocess.run(
            [pg_tool("pg_restore"), "--file", os.devnull, str(archive)],
            env=env,
            stdout=log,
            stderr=log,
            check=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    result = dict(
        file=str(archive.resolve()), sha256=sha(archive.read_bytes()), readable=True
    )
    write(output / "backup.json", result)
    return result


def site_listeners():
    return [
        c
        for c in psutil.net_connections(kind="tcp")
        if c.status == psutil.CONN_LISTEN and c.laddr.port == PORT
    ]


def original_site_processes():
    processes = []
    for pid in {c.pid for c in site_listeners()}:
        require(pid is not None, "Cannot identify website listener PID")
        try:
            process = psutil.Process(pid)
            require(
                website_process(process, ROOT),
                "Website port belongs to another process",
            )
            processes.append(process)
        except psutil.NoSuchProcess:
            continue
    return processes


def process_details(process):
    try:
        return dict(pid=process.pid, command_line=process.cmdline())
    except psutil.Error as error:
        return dict(
            pid=process.pid, command_line=None, inspection_error=type(error).__name__
        )


def listener_details(listener):
    if listener.pid is None:
        return dict(pid=None, command_line=None, inspection_error="UnknownPid")
    try:
        return process_details(psutil.Process(listener.pid))
    except psutil.Error as error:
        return dict(
            pid=listener.pid, command_line=None, inspection_error=type(error).__name__
        )


def wait_for_site_stop(originals, *, timeout=30, clock=None, sleep=None):
    clock, sleep = clock or time.monotonic, sleep or time.sleep
    deadline = clock() + timeout
    while True:
        listeners = site_listeners()
        # Process.is_running also detects PID reuse using process creation time.
        alive = [p for p in originals if p.is_running()]
        if not listeners and not alive:
            return
        remaining = deadline - clock()
        if remaining <= 0:
            raise SiteStopTimeout(
                dict(
                    port=PORT,
                    timeout_seconds=timeout,
                    listeners=[listener_details(c) for c in listeners],
                    original_processes=[process_details(p) for p in alive],
                )
            )
        sleep(min(0.25, remaining))


def site(action, output):
    originals = original_site_processes() if action == "stop" else []
    library = str(ROOT / "scripts/site-task.ps1").replace("'", "''")
    if action == "stop":
        code = f"""$ErrorActionPreference='Stop'; . '{library}' -Library
$sid=[System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$task=Get-SiteTask -Folder (Connect-SiteTaskFolder) -Name ('MapleNotice-'+$sid)
if(-not $task){{throw 'Website task not installed'}}
Assert-SiteTaskOwner -Task $task -Sid $sid
if(-not $task.Enabled){{throw 'Task already disabled; inspect before continuing'}}
$task.Enabled=$false
$task.Stop(0)
"""
    else:
        code = f"""$ErrorActionPreference='Stop'; . '{library}' -Library
$sid=[System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$task=Get-SiteTask -Folder (Connect-SiteTaskFolder) -Name ('MapleNotice-'+$sid)
Assert-SiteTaskOwner -Task $task -Sid $sid
try {{
$task.Enabled=$true
& '{library}' -Action Restart
}} catch {{
$task.Enabled=$false
$task.Stop(0)
throw
}}
"""
    with (output / ("site-" + action + ".log")).open("w", encoding="utf-8") as log:
        subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", code],
            cwd=ROOT,
            stdout=log,
            stderr=log,
            check=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    if action == "stop":
        wait_for_site_stop(originals)


def failure_recovery(state):
    if not state["apply"]:
        return (
            "Read-only planning failed; website and database were not changed. "
            "Regenerate a plan for approval."
        )
    if state["site_state"] == "untouched":
        return (
            "Website was not stopped. Inspect checkpoint/database; "
            "if the plan is stale, regenerate it for approval."
        )
    return (
        "Keep site offline; inspect checkpoint, backup and actual database "
        "before recovery. Site control was attempted; do not rerun blindly."
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--database", choices=["maple_test", "maple_py"], default="maple_test"
    )
    parser.add_argument("--schema")
    parser.add_argument("--artifacts", type=Path, default=BASE / "49-stage3")
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--plan", type=Path)
    args = parser.parse_args(argv)
    require(
        bool(args.plan) == args.apply,
        "Applying requires --apply --plan; planning must omit both",
    )
    if args.database == "maple_test":
        require(
            bool(re.fullmatch(r"py_test_[0-9a-f]{32}", args.schema or "")),
            "Test rollouts require a private schema",
        )
    else:
        require(args.schema is None, "Production uses its default schema")
    batches, runs, calls = load_artifacts(args.artifacts)
    plan = (
        read_plan(args.plan, batches, calls, database=args.database, schema=args.schema)
        if args.apply
        else None
    )
    settings = Settings()
    require(
        not (
            args.apply and args.database == "maple_py" and settings.maple_py_read_only
        ),
        "Website is read-only",
    )
    url = postgres_url(
        getattr(settings, args.database + "_database_url"), args.database
    )
    args.output.mkdir(parents=True, exist_ok=True)
    checkpoint = args.output / "state.json"
    require(
        not checkpoint.exists(),
        "Checkpoint exists; inspect database and saved state before any retry",
    )
    state = dict(
        database=args.database,
        schema=args.schema,
        status="preparing",
        phase="artifacts_verified",
        production=args.database == "maple_py",
        apply=args.apply,
        site_state="untouched",
    )
    write(checkpoint, state)
    database = None
    try:
        database = create_database(url)
        if not args.apply:
            state["phase"] = "planning"
            write(checkpoint, state)
            with transaction(database, args.schema, readonly=True) as connection:
                plan = make_plan(
                    connection,
                    batches,
                    calls,
                    database=args.database,
                    schema=args.schema,
                )
            write(args.output / "plan.json", plan)
            state.update(status="planned", phase="no_writes")
            state["plan_sha256"] = plan["plan_sha256"]
            write(checkpoint, state)
            print(
                json.dumps(
                    {
                        k: plan[k]
                        for k in (
                            "plan_sha256",
                            "rewards_before",
                            "new_rewards",
                            "rewards_after",
                            "reviewed_classes",
                            "reviewed_names_absent_count",
                            "new_names_count",
                            "unclassified_count",
                        )
                    }
                )
            )
            return
        state.update(phase="pre_stop_check", plan_sha256=plan["plan_sha256"])
        write(checkpoint, state)
        with transaction(database, args.schema, readonly=True) as connection:
            verify_plan(connection, plan)
        if args.database == "maple_py":
            state.update(phase="stopping_site", site_state="stop_attempted")
            write(checkpoint, state)
            site("stop", args.output)
            state["site_state"] = "stopped"
        state["phase"] = "post_stop_check"
        write(checkpoint, state)
        with transaction(database, args.schema, readonly=True) as connection:
            verify_plan(connection, plan)
        state["phase"] = "backing_up"
        write(checkpoint, state)
        state["backup"] = backup(url, args.schema, args.output)
        state["phase"] = "migrating"
        write(checkpoint, state)
        if args.database == "maple_py":
            with (args.output / "migration.log").open("w", encoding="utf-8") as log:
                subprocess.run(
                    [sys.executable, "-m", "alembic", "upgrade", HEAD],
                    cwd=ROOT,
                    stdout=log,
                    stderr=log,
                    check=True,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
        with transaction(database, args.schema) as connection:
            write_lock(connection)
            if args.database == "maple_test":
                verify_plan(connection, plan)
                config = Config(str(ROOT / "alembic.ini"))
                config.attributes.update(
                    connection=connection, version_table_schema=args.schema
                )
                command.upgrade(config, HEAD)
            verify_plan(connection, plan, migrated=True)
            state["phase"] = "applying"
            write(checkpoint, state)
            report = apply_data(connection, batches, runs, calls, plan)
            write(args.output / "report-pending-commit.json", report)
        state.update(phase="committed", status="applied")
        write(checkpoint, state)
        write(args.output / "report.json", report)
        if args.database == "maple_py":
            site("restart", args.output)
            state["phase"] = "restart_requested"
            state["site_state"] = "restart_requested"
        write(checkpoint, state)
        print(
            json.dumps(
                dict(
                    database=args.database,
                    rewards=report["rewards_after"],
                    classes=report["classes"],
                    imported_calls=report["imported"]["new"],
                    total_tokens=plan["artifacts"]["tokens"]["total_tokens"],
                )
            )
        )
    except Exception as error:
        # Avoid recording credentials, original prompts or database error payloads.
        if isinstance(error, SiteStopTimeout):
            state["stop_diagnostics"] = error.diagnostics
        state.update(
            status="failed",
            error_type=type(error).__name__,
            reason=str(error)
            if isinstance(error, RolloutError)
            else "Inspect phase logs; database exception details were not copied here.",
            recovery=failure_recovery(state),
        )
        write(checkpoint, state)
        raise RuntimeError(
            "Rollout stopped; inspect checkpoint and local logs before recovery"
        ) from None
    finally:
        if database is not None:
            database.close()


if __name__ == "__main__":
    main()
