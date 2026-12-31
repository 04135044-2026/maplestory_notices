"""Offline-first plans, resumable model batches and guarded classification apply."""

import argparse
import hashlib
import json
import os
import re
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import sqlalchemy as sa

from app.config import ROOT, Settings, postgres_url
from app.db import create_database
from app.qa_call_store import QuestionCalls
from app.qa_keys import question_generator, site_key_source
from app.reward_class_store import apply_models, unclassified_candidates
from app.reward_classes import FINE_TO_BIG
from app.reward_classify import (
    PRINCIPLES_SHA256,
    PROMPT_SHA256,
    PROMPT_VERSION,
    candidates,
    classify,
)
from app.search_terms import normalize_name, reward_type

GOLD_SHA256 = "9ff0a9685fde1ec6ff8588820ba9ff9532ed044b3100407d9b590de361cfef93"
REVISION = "0023_reward_classes"


def digest(data):
    return hashlib.sha256(
        json.dumps(data, ensure_ascii=False, sort_keys=True).encode()
    ).hexdigest()


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("w", encoding="utf-8", newline="\n") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


def append(path, value):
    with path.open("a", encoding="utf-8", newline="\n") as stream:
        stream.write(json.dumps(value, ensure_ascii=False) + "\n")
        stream.flush()
        os.fsync(stream.fileno())


def read_batches(path):
    result = {}
    checkpoints = sorted(path.parent.glob("batch-*.json"))
    if checkpoints:
        for checkpoint in checkpoints:
            value = json.loads(checkpoint.read_text(encoding="utf-8"))
            result[value["batch"]] = value
        return result
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            value = json.loads(line)
            result[value["batch"]] = value
    return result


def gold(split):
    raw = (ROOT / "eval/reward-classes-gold.jsonl").read_bytes()
    if hashlib.sha256(raw).hexdigest() != GOLD_SHA256:
        raise ValueError("Frozen gold changed")
    return [
        r
        for line in raw.decode().splitlines()
        if (r := json.loads(line))["split"] == split
    ]


def input_rows(path=None, split=None):
    if split:
        # Never send gold labels, notes, activities or uncertainty to the model.
        return [
            dict(
                id=r["id"],
                name=r["name"],
                headers=r["headers"],
                old_categories=r["old_categories"],
            )
            for r in gold(split)
        ]
    if path is None:
        raise ValueError("Specify candidate JSON or gold split")
    return candidates(json.loads(path.read_text(encoding="utf-8")))


def connection_options(connection, schema):
    if schema:
        return connection.execution_options(schema_translate_map={None: schema})
    return connection


def check_revision(connection, schema):
    table = sa.Table(
        "alembic_version",
        sa.MetaData(),
        sa.Column("version_num", sa.Text),
        schema=schema,
    )
    if connection.scalar(sa.select(table.c.version_num)) not in {
        REVISION,
        "0024_reward_class_jobs",
        "0025_cash_slot_names",
        "0026_cash_slot_corrections",
        "0027_infographic_versions",
        "0028_calendar_exports",
        "0029_site_summaries",
        "0030_recurrence_anchors",
        "0031_image_drafts",
        "0032_image_rules",
        "0033_infographic_storage",
        "0034_routine_times",
    }:
        raise ValueError(
            "Apply migration 0023_reward_classes in the selected database first"
        )


def generate(
    rows, output, transactions, *, batch_size=25, split=None, retry_service=False
):
    output.mkdir(parents=True, exist_ok=True)
    if (output / "recording-error.json").exists():
        raise ValueError("Repair missing model call records before resuming")
    identity = dict(
        input_sha256=digest(rows),
        prompt_version=PROMPT_VERSION,
        prompt_sha256=PROMPT_SHA256,
        principles_sha256=PRINCIPLES_SHA256,
        batch_size=batch_size,
        split=split,
    )
    manifest_path = output / "manifest.json"
    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if any(manifest[k] != v for k, v in identity.items()):
            raise ValueError("Run inputs or prompt changed; use a new output directory")
    else:
        manifest = dict(identity, run_id="reward-class:" + uuid4().hex)
        write(manifest_path, manifest)
        write(output / "inputs.json", rows)
    source = site_key_source()
    if source is None:
        raise ValueError("Configure the website Gemini key")
    calls = QuestionCalls(
        transactions,
        manifest["run_id"].removeprefix("reward-class:"),
        source,
        purpose="獎勵分類",
        run_id_prefix="reward-class:",
    )
    attempts_path = output / "attempts.jsonl"
    if attempts_path.exists():
        calls.number = len(attempts_path.read_text(encoding="utf-8").splitlines())
    recording_errors = []

    def record(attempt):
        append(attempts_path, attempt)
        try:
            calls(attempt)
        except Exception:
            recording_errors.append(True)
            write(output / "recording-error.json", dict(attempt=calls.number))

    generator = question_generator(source, record)
    path = output / "batches.jsonl"
    previous = read_batches(path)
    for offset in range(0, len(rows), batch_size):
        number = offset // batch_size
        old = previous.get(number)
        if old is not None:
            if not retry_service or not old["trace"].get("failed"):
                continue
            failures = [
                a for a in old["trace"]["generation_attempts"] if not a.get("success")
            ]
            if not failures or any(
                a.get("http_status") not in {429, 503, 504} or a.get("output_received")
                for a in failures
            ):
                raise ValueError("Only documented service failures may be retried")
        batch = rows[offset : offset + batch_size]
        intent = output / f"started-{number:04}.json"
        if intent.exists() and old is None:
            raise ValueError(
                "Unfinished batch attempt requires checking saved call records"
            )
        write(intent, dict(batch=number, ids=[r["id"] for r in batch]))
        labels, trace = classify(generator, batch)
        write(
            output / f"batch-{number:04}.json",
            dict(
                batch=number, ids=[r["id"] for r in batch], labels=labels, trace=trace
            ),
        )
        if recording_errors:
            raise ValueError(
                "Model attempt database recording failed; stop before further calls"
            )
        print(
            json.dumps(
                dict(batch=number, names=len(batch), failed=trace.get("failed", False))
            ),
            flush=True,
        )
    return manifest


def score(output, split):
    manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
    if manifest["input_sha256"] != digest(input_rows(split=split)):
        raise ValueError("Evaluation inputs differ")
    batches = read_batches(output / "batches.jsonl")
    predictions = {
        ident: label
        for batch in batches.values()
        for ident, label in zip(batch["ids"], batch["labels"], strict=True)
    }
    expected = gold(split)
    if set(predictions) != {r["id"] for r in expected}:
        raise ValueError("Evaluation incomplete")
    big = fine = legacy = false_not_item = uncertain = uncertain_correct = 0
    failures = []
    for row in expected:
        actual = predictions[row["id"]]
        actual_big = FINE_TO_BIG.get(actual["fine"])
        big += actual_big == row["big"]
        fine += actual["fine"] == row["fine"]
        legacy += (
            reward_type(row["name"], next(iter(row["old_categories"]), None))
            == row["big"]
        )
        false_not_item += actual["not_item"] and not row["not_item"]
        uncertain += actual["uncertain"]
        uncertain_correct += actual["uncertain"] and actual["fine"] == row["fine"]
        if actual["fine"] != row["fine"] or actual["not_item"] != row["not_item"]:
            failures.append(
                dict(
                    id=row["id"], name=row["name"], expected=row["fine"], actual=actual
                )
            )
    total = len(expected)
    result = dict(
        split=split,
        count=total,
        big_correct=big,
        fine_correct=fine,
        legacy_big_correct=legacy,
        big_accuracy=big / total,
        fine_accuracy=fine / total,
        legacy_big_accuracy=legacy / total,
        false_not_item=false_not_item,
        uncertain=uncertain,
        uncertain_fraction=uncertain / total,
        uncertain_accuracy=uncertain_correct / uncertain if uncertain else None,
        passed=big / total >= 0.95
        and big > legacy
        and fine / total >= 0.85
        and false_not_item == 0,
        failures=failures,
        prompt_version=manifest["prompt_version"],
        principles_sha256=manifest["principles_sha256"],
    )
    write(output / "scores.json", result)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action",
        nargs="?",
        default="plan",
        choices=["plan", "generate", "freeze", "score", "apply"],
    )
    parser.add_argument("--input", type=Path)
    parser.add_argument("--split", choices=["dev", "test"])
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--database", choices=["maple_test", "maple_py"], default="maple_test"
    )
    parser.add_argument("--schema")
    parser.add_argument("--batch-size", type=int, default=25)
    parser.add_argument("--retry-service", action="store_true")
    parser.add_argument("--apply", action="store_true", dest="confirm_apply")
    args = parser.parse_args(argv)
    if args.batch_size < 1 or args.batch_size > 100:
        parser.error("Batch size must be 1..100")
    if args.schema and (
        args.database != "maple_test"
        or not re.fullmatch(r"py_test_[0-9a-f]{32}", args.schema)
    ):
        parser.error("Private schemas require maple_test")
    if args.action == "freeze":
        frozen_path = args.output / "prompt-frozen.json"
        frozen = dict(
            prompt_version=PROMPT_VERSION,
            prompt_sha256=PROMPT_SHA256,
            principles_sha256=PRINCIPLES_SHA256,
        )
        if (
            frozen_path.exists()
            and json.loads(frozen_path.read_text(encoding="utf-8")) != frozen
        ):
            raise ValueError("Frozen prompt cannot be replaced")
        write(frozen_path, frozen)
        return
    if args.action == "apply" and not args.confirm_apply:
        parser.error("Applying classifications requires --apply")
    if args.action == "score":
        print(json.dumps(score(args.output, args.split), ensure_ascii=False))
        return
    if args.action == "apply" and args.input is None and args.split is None:
        rows = json.loads((args.output / "inputs.json").read_text(encoding="utf-8"))
    elif args.input is None and args.split is None:
        settings = Settings()
        database = create_database(
            postgres_url(
                getattr(settings, args.database + "_database_url"), args.database
            )
        )
        try:
            with database.engine.begin() as connection:
                connection.exec_driver_sql("SET TRANSACTION READ ONLY")
                connection = connection_options(connection, args.schema)
                check_revision(connection, args.schema)
                rows = unclassified_candidates(connection)
        finally:
            database.close()
    else:
        rows = input_rows(args.input, args.split)
    if args.action == "plan":
        print(
            json.dumps(
                dict(
                    names=len(rows),
                    estimated_calls=(len(rows) + args.batch_size - 1)
                    // args.batch_size,
                )
            )
        )
        return
    if args.action == "generate" and args.database != "maple_test":
        parser.error("Maintenance generation is restricted to maple_test")
    if args.split == "test":
        frozen = json.loads(
            (args.output.parent / "prompt-frozen.json").read_text(encoding="utf-8")
        )
        if (
            frozen["prompt_sha256"] != PROMPT_SHA256
            or frozen["principles_sha256"] != PRINCIPLES_SHA256
        ):
            raise ValueError("Prompt or principles differ from freeze")
        lock = args.output.parent / "test-run.json"
        identity = dict(output=str(args.output.resolve()), prompt_sha256=PROMPT_SHA256)
        if lock.exists() and json.loads(lock.read_text(encoding="utf-8")) != identity:
            raise ValueError("Test split has already been started")
        write(lock, identity)
    settings = Settings()
    if (
        args.action == "apply"
        and args.database == "maple_py"
        and settings.maple_py_read_only
    ):
        raise ValueError("Website is read-only")
    database = create_database(
        postgres_url(getattr(settings, args.database + "_database_url"), args.database)
    )

    @contextmanager
    def transactions():
        with database.engine.begin() as connection:
            if connection.scalar(sa.text("SELECT current_database()")) != args.database:
                raise ValueError("Database mismatch")
            connection = connection_options(connection, args.schema)
            check_revision(connection, args.schema)
            yield connection

    try:
        with transactions():
            pass
        if args.action == "generate":
            generate(
                rows,
                args.output,
                transactions,
                batch_size=args.batch_size,
                split=args.split,
                retry_service=args.retry_service,
            )
        else:
            if (args.output / "recording-error.json").exists():
                raise ValueError("Repair missing model call records before applying")
            manifest = json.loads(
                (args.output / "manifest.json").read_text(encoding="utf-8")
            )
            if (
                manifest["input_sha256"] != digest(rows)
                or manifest["prompt_sha256"] != PROMPT_SHA256
            ):
                raise ValueError("Apply inputs or prompt differ")
            batches = read_batches(args.output / "batches.jsonl")
            labels = [label for batch in batches.values() for label in batch["labels"]]
            if {normalize_name(r["name"]) for r in labels} != {
                normalize_name(r["name"]) for r in rows
            }:
                raise ValueError("Classification incomplete")
            with transactions() as connection:
                for batch in batches.values():
                    apply_models(
                        connection,
                        batch["labels"],
                        model=batch["trace"].get("actual_model") or "invalid",
                        prompt_version=manifest["prompt_version"],
                    )
            print(json.dumps(dict(applied=len(labels))))
    finally:
        database.close()


if __name__ == "__main__":
    main()
