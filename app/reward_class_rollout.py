"""Prepare or apply the frozen issue 49 rollout; never call a model."""

import argparse
import hashlib
import json
import os
import pickle
import re
import shutil
import socket
import subprocess
import sys
from pathlib import Path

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
from app.reward_classify import (
    PRINCIPLES_SHA256,
    PROMPT_SHA256,
    PROMPT_VERSION,
    candidates,
)
from app.reward_table_backfill import backfill
from app.reward_table_backfill import plan as backfill_plan
from app.search_terms import normalize_name

SOURCE_SHA = "b2ff92353a798d5c4be90683126e8559fe463d956776c8e4f71fb9965e4b1203"
LABELS_SHA = "ac0e2c63a048864b668040a0579a75b9c3719a8024fb83d5b02aa2a5325aea38"
BASE = ROOT / ".scratch/python-rewrite"
HEAD = "0024_reward_class_jobs"
OLD = "0022_search_terms"
TOKEN_FIELDS = ("input_tokens", "output_tokens", "total_tokens", "reasoning_tokens")


class RolloutError(ValueError):
    """An operator-readable precondition failure containing no database payload."""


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


def load_artifacts(snapshot, artifacts):
    raw = snapshot.read_bytes()
    require(sha(raw) == SOURCE_SHA, "Source snapshot checksum differs")
    source = pickle.loads(raw)  # Only the fixed, previously verified local checkpoint.
    for name, expected in (
        ("reward-classes-gold.jsonl", GOLD_SHA256),
        ("reward-classes-principles.md", PRINCIPLES_SHA256),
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
        manifest["prompt_sha256"] == PROMPT_SHA256
        and manifest["prompt_version"] == PROMPT_VERSION
        and manifest["principles_sha256"] == PRINCIPLES_SHA256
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
        len(labels) == 622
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
    return source, batches, runs, calls


def baseline(connection, source, *, schema=None, revision=OLD):
    version = sa.Table(
        "alembic_version",
        sa.MetaData(),
        sa.Column("version_num", sa.Text),
        schema=schema,
    )
    require(
        connection.scalar(sa.select(version.c.version_num)) == revision,
        "Migration revision differs; stop and inspect actual state",
    )
    rewards = [dict(r) for r in connection.execute(sa.select(m.rewards)).mappings()]
    require(
        len(rewards) == 452 and rows_sha(rewards) == rows_sha(source["rewards"]),
        "Reward count or checksum differs from snapshot",
    )
    terms = sorted(
        connection.execute(
            sa.select(
                m.search_category_terms.c.term, m.search_category_terms.c.category
            )
        ).all()
    )
    require(
        terms == [("壁爐", "家具"), ("床", "家具")],
        "Category terms differ from reviewed baseline",
    )
    # Name-only classifications are valid only for the same saved source material.
    for name in source.keys() - {"rewards"}:
        actual = connection.execute(sa.select(m.metadata.tables[name])).mappings().all()
        require(
            rows_sha(actual) == rows_sha(source[name]), "Source table differs: " + name
        )
    return dict(
        rewards=len(rewards),
        rewards_sha256=rows_sha(rewards),
        revision=revision,
        category_terms=[list(t) for t in terms],
    )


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


def split_plan(connection):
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


def apply_data(connection, batches, runs, calls):
    before_calls = totals(connection)
    node_before = node_splits(connection)
    plan = call_import.import_runs(connection, runs)
    require(
        not plan["invalid"] and plan["new"] == 33 and plan["existing"] == 0,
        "Model attempts already present or differ; inspect before retry",
    )
    report = backfill(connection, apply=True)
    require(report["new_rewards"] == 1073, "Backfill count differs from reviewed trial")
    for batch in batches.values():
        apply_models(
            connection,
            batch["labels"],
            model=batch["trace"].get("actual_model") or "invalid",
            prompt_version=PROMPT_VERSION,
        )
    imported = call_import.import_runs(connection, runs, apply=True)
    after_calls = totals(connection)
    require(
        after_calls["count"] - before_calls["count"] == 33,
        "Model call count delta differs",
    )
    for field in TOKEN_FIELDS:
        require(
            after_calls[field] - before_calls[field]
            == sum(r[field] or 0 for r in calls),
            "Model token delta differs: " + field,
        )
    require(
        connection.scalar(sa.select(sa.func.count()).select_from(m.rewards)) == 1525,
        "Final reward count differs",
    )
    stored = {
        r["normalized_name"]: dict(r)
        for r in connection.execute(sa.select(m.reward_class_models)).mappings()
    }
    require(
        len(stored) == 622 and not unclassified_candidates(connection),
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
    return dict(
        rewards_before=452,
        rewards_after=1525,
        classes=622,
        calls_before=before_calls,
        calls_after=after_calls,
        imported=imported,
        node_manual_splits=[
            {
                **r,
                "rewards_before": r["rewards"],
                "rewards_after": node_after[r["id"]]["rewards"],
            }
            for r in node_before
        ],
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


def site(action, output):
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
$deadline=(Get-Date).AddSeconds(30)
while($task.State -in 2,4){{
if((Get-Date) -ge $deadline){{throw 'Website did not stop'}}
Start-Sleep -Milliseconds 250
}}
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
        with socket.socket() as probe:
            require(
                probe.connect_ex(("127.0.0.1", 3221)) != 0,
                "Port 3221 is still listening; no database writes allowed",
            )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--database", choices=["maple_test", "maple_py"], default="maple_test"
    )
    parser.add_argument("--schema")
    parser.add_argument(
        "--snapshot", type=Path, default=BASE / "49-stage1/source-snapshot.pickle"
    )
    parser.add_argument("--artifacts", type=Path, default=BASE / "49-stage3")
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    if args.database == "maple_test":
        require(
            bool(re.fullmatch(r"py_test_[0-9a-f]{32}", args.schema or "")),
            "Test rollouts require a private schema",
        )
    else:
        require(args.schema is None, "Production uses its default schema")
    source, batches, runs, calls = load_artifacts(args.snapshot, args.artifacts)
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
    )
    write(checkpoint, state)
    database = None
    try:
        if args.apply and args.database == "maple_py":
            state["phase"] = "stopping_site"
            write(checkpoint, state)
            site("stop", args.output)
        database = create_database(url)
        with database.engine.begin() as connection:
            connection = (
                connection.execution_options(schema_translate_map={None: args.schema})
                if args.schema
                else connection
            )
            if not args.apply:
                connection.exec_driver_sql("SET TRANSACTION READ ONLY")
            require(
                connection.scalar(sa.text("SELECT current_database()"))
                == args.database,
                "Database mismatch",
            )
            if args.apply:
                write_lock(connection)
            state["baseline"] = baseline(connection, source, schema=args.schema)
            write(checkpoint, state)
            trial = backfill(connection)
            write(
                args.output / "plan.json",
                {k: v for k, v in trial.items() if k != "candidates"}
                | dict(
                    node_manual_splits=split_plan(connection),
                    model_calls=33,
                    total_tokens=124469,
                ),
            )
        if not args.apply:
            state.update(status="planned", phase="no_writes")
            write(checkpoint, state)
            return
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
        with database.engine.begin() as connection:
            connection = (
                connection.execution_options(schema_translate_map={None: args.schema})
                if args.schema
                else connection
            )
            write_lock(connection)
            if args.database == "maple_test":
                baseline(connection, source, schema=args.schema)
                config = Config(str(ROOT / "alembic.ini"))
                config.attributes.update(
                    connection=connection, version_table_schema=args.schema
                )
                command.upgrade(config, HEAD)
            baseline(connection, source, schema=args.schema, revision=HEAD)
            state["phase"] = "applying"
            write(checkpoint, state)
            report = apply_data(connection, batches, runs, calls)
            write(args.output / "report-pending-commit.json", report)
        state.update(phase="committed", status="applied")
        write(checkpoint, state)
        write(args.output / "report.json", report)
        if args.database == "maple_py":
            site("restart", args.output)
            state["phase"] = "restart_requested"
        write(checkpoint, state)
        print(
            json.dumps(
                dict(
                    database=args.database,
                    rewards=1525,
                    classes=622,
                    imported_calls=33,
                    total_tokens=124469,
                )
            )
        )
    except Exception as error:
        # Avoid recording credentials, original prompts or database error payloads.
        state.update(
            status="failed",
            error_type=type(error).__name__,
            reason=str(error)
            if isinstance(error, RolloutError)
            else "Inspect phase logs; database exception details were not copied here.",
            recovery=(
                "Keep site offline; inspect state/backup and actual database. "
                "Do not rerun blindly. Restore before.dump to a separate "
                "maple_test database to inspect before restoring production."
            ),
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
