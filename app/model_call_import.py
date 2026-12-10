"""Import attempt metadata from local JSONL runs; default to a read-only plan."""

import argparse
import hashlib
import json
import math
import os
import subprocess
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert

from app import models as m
from app.config import Settings, postgres_url
from app.db import create_database
from app.error_redaction import redact_error_message
from app.notice_jobs import write_lock

PURPOSES = ("摘要產生", "摘要試跑", "評估", "獎勵分類")
KEYS = ("run_id", "target_key", "attempt_number")


def fingerprint(value):
    return hashlib.sha256(
        json.dumps(
            value, sort_keys=True, ensure_ascii=False, separators=(",", ":")
        ).encode()
    ).hexdigest()


def available(connection):
    schema = (
        connection.get_execution_options()
        .get("schema_translate_map", {})
        .get(None, "public")
    )
    return sa.inspect(connection).has_table("model_calls", schema=schema)


def number(value, *, integer=False):
    if value is None:
        return None
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value < 0
    ):
        raise ValueError("Invalid nonnegative number")
    if integer and int(value) != value:
        raise ValueError("Expected an integer")
    return int(value) if integer else value


def timestamp(value):
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError("Attempt time requires a timezone")
    return parsed


def read_run(directory, purpose):
    """Whitelist fields, merge stop records, and number attempts chronologically."""
    if purpose not in PURPOSES:
        raise ValueError("Unknown model call purpose")
    directory = Path(directory).resolve()
    identity_file = next(
        (
            directory / name
            for name in (
                "identity.json",
                "manifest.json",
                "state.json",
                "configuration.json",
            )
            if (directory / name).is_file()
        ),
        None,
    )
    if identity_file is None:
        raise ValueError("Run requires a saved identity or evaluation configuration")
    identity = json.loads(identity_file.read_text(encoding="utf-8"))
    if not isinstance(identity, dict):
        raise ValueError("Invalid run identity")
    identity = identity.get("identity", identity)
    run_id = fingerprint(
        {"directory": os.path.normcase(str(directory)), "identity": identity}
    )
    files = [directory / "methods.jsonl", directory / "quota-stops.jsonl"]
    if purpose == "獎勵分類":
        files = [directory / "attempts.jsonl"]
    if not files[0].exists() and purpose == "評估":
        # Organization keeps every attempt; QA keeps details and archived stops.
        files = sorted(directory.rglob("attempts.jsonl"))
        files += sorted(
            file
            for file in directory.rglob("details.jsonl")
            if not (file.parent / "attempts.jsonl").exists()
        )
        files += sorted(directory.rglob("quota-stops.jsonl"))
    records, invalid, seen = [], [], set()
    if not any(file.exists() for file in files):
        raise ValueError("Run has no attempt records")
    for file in files:
        if not file.exists():
            continue
        for line_number, line in enumerate(
            file.read_text(encoding="utf-8").splitlines(), 1
        ):
            if not line.strip():
                continue
            try:
                row = json.loads(line)
                if not isinstance(row, dict):
                    raise ValueError("Expected an object")
                if purpose == "獎勵分類":
                    row = {
                        "generated_at": row["started_at"],
                        "trace": {"generation_attempts": [row]},
                    }
                if file.name == "quota-stops.jsonl" and not any(
                    key in row for key in ("row", "questions")
                ):
                    if (
                        row.get("reason") == "HTTP_429_CONSECUTIVE"
                        and "row_hashes" in row
                    ):
                        continue
                    raise ValueError("Unknown stop record")
                unwrapped = (
                    row["questions"]
                    if "questions" in row and file.name == "quota-stops.jsonl"
                    else [row.get("row", row)]
                )
                if not isinstance(unwrapped, list):
                    raise ValueError("Invalid archived attempt rows")
                for row in unwrapped:
                    if "response" in row:
                        response = row["response"] or {}
                        if (
                            purpose == "評估"
                            and row.get("error")
                            and not response.get("trace", {}).get("generation_attempts")
                        ):
                            continue  # Evaluator transport errors made no model call.
                        row = {
                            **response,
                            "method_id": row.get("method_id")
                            or response.get("method_id"),
                        }
                    attempts = row["trace"]["generation_attempts"]
                    if not isinstance(attempts, list):
                        raise ValueError("Invalid attempt list")
                    digest = fingerprint(row)
                    if digest in seen:
                        continue
                    seen.add(digest)
                    if not attempts:
                        continue
                    time = row.get("generated_at") or attempts[0].get("started_at")
                    records.append(
                        (
                            timestamp(time),
                            digest,
                            row,
                            str(file.relative_to(directory)),
                            line_number,
                        )
                    )
            except (ValueError, TypeError, KeyError, AttributeError) as error:
                invalid.append(
                    {
                        "file": str(file.relative_to(directory)),
                        "line": line_number,
                        "error": str(error),
                    }
                )
    counters = Counter()
    rows = []
    for _, _, row, file, line in sorted(
        records, key=lambda record: (record[0], record[1])
    ):
        try:
            target = row.get("method_id")
            if target is not None and not isinstance(target, str):
                raise ValueError("Invalid method ID")
            target = target or ""
            for attempt in row["trace"]["generation_attempts"]:
                if any(
                    not isinstance(attempt.get(key), bool)
                    for key in ("success", "fallback")
                ):
                    raise ValueError("Missing success or fallback flag")
                if any(
                    not isinstance(attempt.get(key), str) or not attempt[key]
                    for key in ("provider", "configured_model")
                ):
                    raise ValueError("Missing provider or model")
                counters[target] += 1
                retry = number(attempt["retry"], integer=True)
                if retry is None:
                    raise ValueError("Missing retry number")
                usage = attempt.get("usage") or {}
                started = attempt.get("started_at")
                duration = number(attempt.get("duration_seconds"))
                payload = row.get("input")
                rows.append(
                    {
                        "run_id": run_id,
                        "target_key": target,
                        "attempt_number": counters[target],
                        "purpose": purpose,
                        "key_source": "網站",
                        "method_id": target or None,
                        **{
                            key: attempt.get(key)
                            for key in (
                                "provider",
                                "configured_model",
                                "actual_model",
                                "fallback",
                                "success",
                                "error_type",
                            )
                        },
                        "retry": retry,
                        "http_status": number(attempt.get("http_status"), integer=True),
                        "service_code": str(attempt["service_code"])
                        if attempt.get("service_code") is not None
                        else None,
                        "error_message": redact_error_message(attempt["error_message"])
                        if attempt.get("error_message") is not None
                        else None,
                        **{
                            key: number(usage.get(key), integer=True)
                            for key in ("input_tokens", "output_tokens", "total_tokens")
                        },
                        "reasoning_tokens": number(
                            (usage.get("output_token_details") or {}).get("reasoning"),
                            integer=True,
                        ),
                        "duration_ms": None if duration is None else duration * 1000,
                        "retry_delay_seconds": number(
                            attempt.get("retry_delay_seconds")
                        ),
                        "occurred_at": timestamp(started or row.get("generated_at")),
                        "time_precision": "attempt_start"
                        if started
                        else "method_completed",
                        "input_hash": row.get("input_hash")
                        or attempt.get("input_hash"),
                        "input_chars": len(json.dumps(payload, ensure_ascii=False))
                        if payload is not None
                        else number(attempt.get("input_chars"), integer=True),
                    }
                )
        except (ValueError, TypeError, KeyError, AttributeError) as error:
            invalid.append({"file": file, "line": line, "error": str(error)})
    return rows, invalid


def import_runs(connection, runs, *, apply=False):
    """Validate the complete batch before any insert; caller owns transaction."""
    if (
        connection.engine.url.database not in {"maple_test", "maple_py"}
        or connection.scalar(sa.text("SELECT current_database()"))
        != connection.engine.url.database
    ):
        raise ValueError("Imports require selected maple_test or maple_py")
    rows, invalid = {}, []
    for directory, purpose in runs:
        records, errors = read_run(directory, purpose)
        invalid.extend({"run": str(directory), **error} for error in errors)
        for row in records:
            key = tuple(row[k] for k in KEYS)
            if key in rows and rows[key] != row:
                invalid.append({"error": "Conflicting run metadata"})
            rows[key] = row
    if not available(connection):
        raise ValueError("Apply migration 0018_model_calls before importing")
    if apply:
        write_lock(connection)
    existing = {
        tuple(row[k] for k in KEYS): dict(row)
        for row in connection.execute(
            sa.select(m.model_calls).where(
                m.model_calls.c.run_id.in_({r["run_id"] for r in rows.values()})
            )
        ).mappings()
    }
    for key, row in rows.items():
        if key in existing and existing[key] != row:
            invalid.append(
                {"error": "Existing attempt differs from artifact", "attempt": key}
            )
    new = [row for key, row in rows.items() if key not in existing]
    report = {
        "new": len(new),
        "existing": len(rows) - len(new),
        "invalid": invalid,
        "applied": False,
    }
    if apply and invalid:
        raise ValueError(
            "Invalid artifact rows; entire import rejected: "
            + json.dumps(invalid, ensure_ascii=False)
        )
    if apply:
        for start in range(0, len(new), 100):
            connection.execute(insert(m.model_calls).values(new[start : start + 100]))
        report["applied"] = True
    return report


def auto_import(directory, purpose):
    """Best effort only: JSONL results and generation exit status take priority."""
    try:
        settings = Settings()
        if settings.maple_py_database_url is None:
            raise ValueError("Configure MAPLE_PY_DATABASE_URL")
        database = create_database(
            postgres_url(settings.maple_py_database_url, "maple_py")
        )
        try:
            with database.engine.begin() as connection:
                import_runs(connection, [(directory, purpose)], apply=True)
        finally:
            database.close()
    except Exception:
        command = subprocess.list2cmdline(
            [
                sys.executable,
                "-m",
                "app.model_call_import",
                "--input",
                str(Path(directory).resolve()),
                "--purpose",
                purpose,
                "--apply",
            ]
        )
        print(
            "警告：模型呼叫紀錄未匯入；JSONL 與產生結果已保留。補匯入：" + command,
            file=sys.stderr,
        )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, action="append", required=True)
    parser.add_argument("--purpose", choices=PURPOSES, required=True)
    parser.add_argument(
        "--database", choices=["maple_py", "maple_test"], default="maple_py"
    )
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    settings = Settings()
    url = getattr(settings, args.database + "_database_url")
    if url is None:
        raise ValueError("Configure selected database URL")
    database = create_database(postgres_url(url, args.database))
    try:
        with database.engine.begin() as connection:
            if not args.apply:
                connection.exec_driver_sql("SET TRANSACTION READ ONLY")
            report = import_runs(
                connection,
                [(directory, args.purpose) for directory in args.input],
                apply=args.apply,
            )
            print(json.dumps(report, ensure_ascii=False, default=str))
            if report["invalid"]:
                raise SystemExit(2)
    finally:
        database.close()


if __name__ == "__main__":
    main()
