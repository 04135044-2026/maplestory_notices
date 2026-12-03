"""Maintainer-approved, organization-only output-free HTTP 402 pauses."""

import hashlib
import json
from datetime import UTC, datetime

from eval.qa_recovery import Recovery, attempts, read_rows, replace_rows

ORIGINAL_402_IDENTITY = (
    "c6e49fb88b368f869c38d4097fd892d51856a0a5d3c11104156d471fc1700049"
)
UPGRADE_FILES = {
    "app/organization_eval.py",
    "app/organization_recovery.py",
    "eval/README.md",
}


def identity_hash(identity):
    return hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()


def validate_402_upgrade(before, after):
    """Permit only the approved interrupted run and its three affected files."""
    if identity_hash(before) != ORIGINAL_402_IDENTITY:
        raise ValueError("Not the approved interrupted organization run")
    if {k: v for k, v in before.items() if k != "implementation"} != {
        k: v for k, v in after.items() if k != "implementation"
    }:
        raise ValueError("402 upgrade cannot change models, prompt, inputs or interval")
    old = {k.replace("\\", "/"): v for k, v in before["implementation"].items()}
    new = {k.replace("\\", "/"): v for k, v in after["implementation"].items()}
    changed = {k for k in old.keys() | new.keys() if old.get(k) != new.get(k)}
    if changed != UPGRADE_FILES or not old.keys() <= new.keys():
        raise ValueError("Only the registered 402 implementation difference is allowed")
    return {k: {"before": old.get(k), "after": new.get(k)} for k in sorted(changed)}


def payment_pause(row):
    history = attempts(row)
    return bool(
        (row.get("error") or {}).get("code") == "GENERATION_FAILED"
        and history
        and history[-1].get("http_status") == 402
        and all(not a.get("output_received") and not a.get("success") for a in history)
    )


def append_payment_stop(output, row, *, migrated=False):
    """Append and fsync; never rewrite previous quota-stop records."""
    event = {
        "time": datetime.now(UTC).isoformat(),
        "reason": "HTTP_402_NO_OUTPUT",
        "policy": "org-402-v1",
        "row": row,
        "source_row_sha256": identity_hash(row),
        "migrated_from_details": migrated,
    }
    with (output / "quota-stops.jsonl").open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(event, ensure_ascii=False) + "\n")
        stream.flush()
        import os

        os.fsync(stream.fileno())


def archive_payment_rows(output):
    """Move only original output-free 402 rows out of scored details, idempotently."""
    details = read_rows(output / "details.jsonl")
    paused = [row for row in details if payment_pause(row)]
    existing = {
        e.get("source_row_sha256") for e in read_rows(output / "quota-stops.jsonl")
    }
    for row in paused:
        if identity_hash(row) not in existing:
            append_payment_stop(output, row, migrated=True)
            existing.add(identity_hash(row))
    if paused:
        replace_rows(
            output / "details.jsonl", [r for r in details if not payment_pause(r)]
        )
    return paused


class OrganizationRecovery(Recovery):
    stop_code = "QUOTA_STOP"

    def accept(self, row):
        if not payment_pause(row):
            return super().accept(row)
        self.clear_guard()
        self.flush()
        append_payment_stop(self.output, row)
        self.stop_code = "PAYMENT_REQUIRED"
        self.stopped = True
