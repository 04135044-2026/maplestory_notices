"""Apply reviewed org-v2 artifacts per activity; default to a read-only plan."""

import argparse
import json
from datetime import UTC, datetime
from pathlib import Path

import sqlalchemy as sa

from app.config import Settings, postgres_url
from app.db import create_database
from app.notice_jobs import write_lock
from app.summary_content import PROMPT, PROMPT_FROZEN_SHA256, fingerprint
from app.summary_generate import append
from app.summary_sources import load_contexts, select_methods
from app.summary_store import (
    available,
    insert_summary,
    validate_record,
)
from eval.qa_recovery import read_rows


def load_results(directory, notice_ids):
    import hashlib

    identity = json.loads((directory / "identity.json").read_text(encoding="utf-8"))
    if identity["prompt"] != "org-v2" or identity["prompt_hash"] != fingerprint(PROMPT):
        raise ValueError("Results do not use the frozen org-v2 prompt")
    if (
        hashlib.sha256(
            (directory / "prompt.txt").read_text(encoding="utf-8").encode()
        ).hexdigest()
        != PROMPT_FROZEN_SHA256
    ):
        raise ValueError("Saved prompt differs from frozen org-v2")
    inputs = {r["method_id"]: r for r in identity["inputs"]}
    latest = {}
    for row in read_rows(directory / "methods.jsonl"):
        if row.get("notice_id") not in notice_ids or not row.get("terminal"):
            continue
        identity_row = inputs.get(row["method_id"])
        if identity_row is None or any(
            identity_row[k] != row[k]
            for k in ("notice_id", "rule_version", "input_hash", "split_hash")
        ):
            raise ValueError("Method does not match run identity")
        if row["status"] in {"generated", "no_text"}:
            latest[row["method_id"]] = row
    return list(latest.values())


def plan_activity(connection, activity_id, records):
    if activity_id.startswith("agent-"):
        raise ValueError("Agent summaries cannot be replaced")
    if any(r["activity_id"] != activity_id for r in records):
        raise ValueError("Activity scope mismatch")
    contexts = {
        c["method_id"]: c
        for c in load_contexts(connection, [r["notice_id"] for r in records])
        if c["activity_id"] == activity_id
    }
    plans = []
    for record in records:
        context = contexts.get(record["method_id"])
        reason = "not_current_method" if context is None else None
        validated = None
        if context:
            validated, reason = validate_record(record, context)
            if reason is None and context["has_summary"]:
                reason = "already_has_summary"
        plans.append(
            {
                "method_id": record["method_id"],
                "eligible": reason is None,
                "skip_reason": reason,
                "rejected_facts": len(validated["rejected_facts"]) if validated else 0,
                "context": context,
                "validated": validated,
                "record": record,
            }
        )
    return plans


def apply_activity(connection, activity_id, records, now):
    if (
        connection.engine.url.database not in {"maple_py", "maple_test"}
        or connection.scalar(sa.text("SELECT current_database()"))
        != connection.engine.url.database
    ):
        raise ValueError("Summary writes require the selected maple_py or maple_test")
    with connection.begin_nested():
        write_lock(connection)
        if not available(connection):
            raise ValueError("Apply summary migrations before writing")
        plans = plan_activity(connection, activity_id, records)
        for plan in plans:
            plan["applied"] = plan["eligible"]
            if plan["eligible"]:
                plan["run_id"] = insert_summary(
                    connection, plan["context"], plan["record"], plan["validated"], now
                )
        return plans


def public_plan(plan):
    return {
        k: v for k, v in plan.items() if k not in {"context", "validated", "record"}
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--database", choices=["maple_py", "maple_test"], default="maple_py"
    )
    parser.add_argument("--notice-id", action="append", required=True)
    parser.add_argument("--method-id", action="append", default=[])
    parser.add_argument("--exclude-method-id", action="append", default=[])
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    records = load_results(args.input, args.notice_id)
    settings = Settings()
    url = getattr(settings, args.database + "_database_url")
    if url is None:
        raise ValueError("Configure selected database URL")
    db = create_database(postgres_url(url, args.database))
    failed = False
    try:
        with db.engine.begin() as connection:
            connection.exec_driver_sql("SET TRANSACTION READ ONLY")
            contexts = load_contexts(connection, args.notice_id)
            selected = select_methods(contexts, args.method_id, args.exclude_method_id)
            ids = {c["method_id"] for c in selected}
            if (
                set(args.method_id)
                - set(args.exclude_method_id)
                - {r["method_id"] for r in records}
            ):
                raise ValueError("Selected method has no completed result")
        if args.exclude_method_id:
            append(
                args.output,
                {
                    "mode": "apply" if args.apply else "dry-run",
                    "excluded_methods": [
                        {
                            "method_id": c["method_id"],
                            "activity_id": c["activity_id"],
                            "skip_reason": "excluded_by_request",
                        }
                        for c in contexts
                        if c["method_id"] in args.exclude_method_id
                    ],
                },
            )
        groups = {}
        for record in records:
            if (not args.method_id or record["method_id"] in ids) and record[
                "method_id"
            ] not in args.exclude_method_id:
                groups.setdefault(record["activity_id"], []).append(record)
        for aid, records in sorted(groups.items()):
            try:
                with db.engine.begin() as connection:
                    if args.apply:
                        plans = apply_activity(
                            connection, aid, records, datetime.now(UTC)
                        )
                    else:
                        connection.exec_driver_sql("SET TRANSACTION READ ONLY")
                        plans = plan_activity(connection, aid, records)
                result = {
                    "activity_id": aid,
                    "mode": "apply" if args.apply else "dry-run",
                    "methods": [public_plan(p) for p in plans],
                }
            except Exception as exc:
                failed = True
                result = {
                    "activity_id": aid,
                    "mode": "apply" if args.apply else "dry-run",
                    "error_type": type(exc).__name__,
                }
            append(args.output, result)
            print(json.dumps(result, ensure_ascii=False), flush=True)
    finally:
        db.close()
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
