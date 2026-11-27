"""Service-only QA recovery; decisions never inspect questions or gold IDs."""

import json
import time
from datetime import UTC, datetime


def read_rows(path):
    return (
        [json.loads(s) for s in path.read_text(encoding="utf-8").splitlines() if s]
        if path.exists()
        else []
    )


def replace_rows(path, rows):
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows),
        encoding="utf-8",
    )
    # OneDrive/Windows readers can briefly hold the destination during replace.
    for retry in range(10):
        try:
            temporary.replace(path)
            break
        except PermissionError:
            if retry == 9:
                raise
            time.sleep(0.05 * (retry + 1))


def attempts(row):
    return row.get("response", {}).get("trace", {}).get("generation_attempts", [])


def evaluator_transport_failure(row):
    return (row.get("error") or {}).get("code") in {
        "TimeoutError",
        "URLError",
    } and not row.get("response")


def service_failure(row):
    history = attempts(row)
    return (
        (row.get("error") or {}).get("code") == "GENERATION_FAILED"
        and bool(history)
        and all(
            not a.get("success")
            and not a.get("output_received")
            and (
                a.get("http_status") in {429, 503, 504}
                or a.get("service_code") == "MODEL_CONNECTION_FAILED"
                or a.get("error_type")
                in {
                    "TimeoutError",
                    "TimeoutExpired",
                    "ConnectError",
                    "ConnectionError",
                    "ReadTimeout",
                    "ConnectTimeout",
                }
                # The original Codex transport reports its 180s timeout as 502.
                or (
                    a.get("provider") == "codex"
                    and a.get("http_status") == 502
                    and a.get("duration_seconds", 0) >= 180
                )
            )
            for a in history
        )
    )


def quota_failure(row):
    if not service_failure(row):
        return False
    history = attempts(row)

    def identity(attempt):
        return (
            attempt.get("provider"),
            attempt.get("configured_model"),
            attempt.get("fallback"),
        )

    terminal = identity(history[-1])
    return all(a.get("http_status") == 429 for a in history if identity(a) == terminal)


class Recovery:
    def __init__(self, output, details, quota_guard=None):
        self.output, self.details = output, details
        self.history_path = output / "recovery-history.jsonl"
        self.history = read_rows(self.history_path)
        self.pending_path = output / "quota-pending.jsonl"
        self.tail_path = output / "quota-tail.jsonl"
        self.pending = read_rows(self.pending_path)
        self.stopped = False
        self.quota_guard = quota_guard if quota_guard is not None else []
        for row in self.pending:
            original = next(
                (
                    r
                    for r in self.details
                    if (r["id"], r["mode"]) == (row["id"], row["mode"])
                ),
                None,
            )
            self.quota_guard.append((self, row, original))
        if not self.pending:
            for entry in read_rows(self.tail_path):
                self.quota_guard.append((self, entry["row"], entry["original"]))

    def previous(self, identity):
        return next(
            (
                r
                for r in self.pending + self.details
                if (r["id"], r["mode"]) == identity
            ),
            None,
        )

    def eligible(self, row):
        limit = row.get("recovery_limit", 1 if evaluator_transport_failure(row) else 2)
        return (service_failure(row) or evaluator_transport_failure(row)) and row.get(
            "recovery_round", 0
        ) < limit

    def save(self):
        replace_rows(self.output / "details.jsonl", self.details)
        replace_rows(self.pending_path, self.pending)
        replace_rows(
            self.tail_path,
            [
                {"row": row, "original": original}
                for owner, row, original in self.quota_guard
                if owner is self
            ],
        )

    def clear_guard(self):
        for owner in {owner for owner, _, _ in self.quota_guard}:
            replace_rows(owner.tail_path, [])
        self.quota_guard.clear()

    def commit(self, row):
        old = self.previous((row["id"], row["mode"]))
        if old is not None:
            event = {
                "id": old["id"],
                "mode": old["mode"],
                "recovery_round": old.get("recovery_round", 0),
                "previous": old,
            }
            if not any(
                (e["id"], e["mode"], e["recovery_round"])
                == (event["id"], event["mode"], event["recovery_round"])
                for e in self.history
            ):
                self.history.append(event)
                replace_rows(self.history_path, self.history)
            self.details.remove(old)
        self.details.append(row)

    def accept(self, row):
        previous = self.previous((row["id"], row["mode"]))
        if previous is not None:
            if evaluator_transport_failure(previous):
                row["recovery_limit"] = 1
            elif "recovery_limit" in previous:
                row["recovery_limit"] = previous["recovery_limit"]
        if quota_failure(row):
            old = self.previous((row["id"], row["mode"]))
            self.pending.append(row)
            self.quota_guard.append((self, row, old))
            replace_rows(self.pending_path, self.pending)
            if len(self.quota_guard) == 3:
                event = {
                    "time": datetime.now(UTC).isoformat(),
                    "questions": [
                        {**r, "group": owner.output.name}
                        for owner, r, _ in self.quota_guard
                    ],
                }
                owners = {owner for owner, _, _ in self.quota_guard}
                originals = {}
                for owner, current, original in self.quota_guard:
                    originals.setdefault(
                        (owner, current["id"], current["mode"]), original
                    )
                for (owner, identity, mode), original in originals.items():
                    owner.details[:] = [
                        r
                        for r in owner.details
                        if (r["id"], r["mode"]) != (identity, mode)
                    ]
                    if original is not None:
                        owner.details.append(original)
                for owner in owners:
                    path = owner.output / "quota-stops.jsonl"
                    replace_rows(path, read_rows(path) + [event])
                    owner.pending = []
                    owner.save()
                    report_path = owner.output / "report.json"
                    if report_path.exists():
                        from scoring import summarize

                        report = json.loads(report_path.read_text(encoding="utf-8"))
                        report.update(
                            complete=False,
                            completed_requests=len(owner.details),
                            metrics=summarize(owner.details),
                        )
                        report_path.write_text(
                            json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                            encoding="utf-8",
                        )
                self.clear_guard()
                self.stopped = True
            return
        self.clear_guard()
        self.flush()
        self.commit(row)
        self.save()

    def flush(self):
        pending, self.pending = self.pending, []
        for row in pending:
            self.commit(row)
        self.save()
