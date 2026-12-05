"""Checkpointed org-v2 generation; the default command only creates a plan."""

import argparse
import json
import os
from datetime import UTC, datetime
from pathlib import Path

from app.organization_recovery import payment_pause
from app.summary_content import PROMPT, fingerprint, prepare_input, summarize_method
from eval.qa_recovery import quota_failure, read_rows, service_failure


def append(path, row):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(row, ensure_ascii=False) + "\n")
        stream.flush()
        os.fsync(stream.fileno())


def failure_row(result):
    return {"error": {"code": "GENERATION_FAILED"}, "response": result}


class SummaryRun:
    def __init__(self, output, identity, *, resume=False, prompt_reason=None):
        self.output = Path(output)
        self.output.mkdir(parents=True, exist_ok=True)
        state = self.output / "identity.json"
        if state.exists():
            if not resume or json.loads(state.read_text(encoding="utf-8")) != identity:
                raise ValueError("Resume requires identical inputs, prompt and models")
        else:
            if not prompt_reason or not prompt_reason.strip():
                raise ValueError("A new run requires an explicit prompt reason")
            if any(self.output.iterdir()):
                raise ValueError("New run needs an empty output directory")
            state.write_text(
                json.dumps(identity, ensure_ascii=False, sort_keys=True),
                encoding="utf-8",
            )
            (self.output / "prompt.txt").write_text(PROMPT, encoding="utf-8")
            append(
                self.output / "prompt-history.jsonl",
                {
                    "prompt_version": "org-v2",
                    "prompt_hash": fingerprint(PROMPT),
                    "reason": prompt_reason.strip(),
                },
            )
        self.rows = read_rows(self.output / "methods.jsonl")

    def generate(self, contexts, generator):
        tail = []
        released = {
            value
            for event in read_rows(self.output / "quota-stops.jsonl")
            for value in event.get("row_hashes", [])
        }
        # Pending consecutive 429s survive process interruption, but not a logged stop.
        for event in read_rows(self.output / "quota-events.jsonl"):
            if event["event"] == "pending":
                tail.append(event)
            else:
                tail = []
        for context in contexts:
            if context.get("has_summary"):
                continue
            previous = [r for r in self.rows if r["method_id"] == context["method_id"]]
            if any(r["terminal"] for r in previous):
                continue
            while True:
                result = summarize_method(generator, context)
                result.update(
                    {
                        k: context[k]
                        for k in (
                            "notice_id",
                            "activity_id",
                            "rule_version",
                            "split_hash",
                        )
                    }
                )
                result["generated_at"] = datetime.now(UTC).isoformat()
                wrapped = failure_row(result)
                if result["status"] == "failed" and payment_pause(wrapped):
                    append(
                        self.output / "quota-stops.jsonl",
                        {"reason": "HTTP_402_NO_OUTPUT", "row": result},
                    )
                    append(self.output / "quota-events.jsonl", {"event": "stop"})
                    return "quota_stopped"
                history = result["trace"]["generation_attempts"]
                parse_failure = result["status"] == "failed" and any(
                    a.get("output_received") for a in history
                )
                parse_tries = sum(
                    any(
                        a.get("output_received")
                        for a in r["trace"]["generation_attempts"]
                    )
                    for r in previous
                    if r["status"] == "failed"
                )
                service_tries = sum(
                    service_failure(failure_row(r)) and fingerprint(r) not in released
                    for r in previous
                )
                retry = (parse_failure and parse_tries < 1) or (
                    result["status"] == "failed"
                    and service_failure(wrapped)
                    and service_tries < 2
                )
                result["terminal"] = not retry
                # A 429 stop leaves the current and preceding quota failures pending.
                is_quota = result["status"] == "failed" and quota_failure(wrapped)
                if is_quota:
                    result["terminal"] = False
                    event = {
                        "event": "pending",
                        "method_id": context["method_id"],
                        "row_hash": fingerprint(result),
                    }
                    append(self.output / "quota-events.jsonl", event)
                    tail.append(event)
                else:
                    if tail:
                        append(self.output / "quota-events.jsonl", {"event": "reset"})
                    tail = []
                append(self.output / "methods.jsonl", result)
                self.rows.append(result)
                previous.append(result)
                if len(tail) >= 3:
                    append(
                        self.output / "quota-stops.jsonl",
                        {
                            "reason": "HTTP_429_CONSECUTIVE",
                            "methods": [e["method_id"] for e in tail],
                            "row_hashes": [e["row_hash"] for e in tail],
                        },
                    )
                    append(self.output / "quota-events.jsonl", {"event": "stop"})
                    return "quota_stopped"
                if not retry:
                    break
        pending = {r["method_id"] for r in self.rows if not r["terminal"]} - {
            r["method_id"] for r in self.rows if r["terminal"]
        }
        return "pending" if pending else "complete"


def run_identity(contexts, models, interval):
    return {
        "prompt": "org-v2",
        "prompt_hash": fingerprint(PROMPT),
        "models": models,
        "interval": interval,
        "inputs": [
            {
                "method_id": c["method_id"],
                "notice_id": c["notice_id"],
                "rule_version": c["rule_version"],
                "split_hash": c["split_hash"],
                "input_hash": prepare_input(c)["input_hash"],
            }
            for c in contexts
        ],
    }


def main(argv=None):
    from app.config import Settings, postgres_url
    from app.db import create_database
    from app.summary_sources import load_contexts, select_methods

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--notice-id", action="append", required=True)
    parser.add_argument("--method-id", action="append", default=[])
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--prompt-reason")
    args = parser.parse_args(argv)
    settings = Settings()
    if settings.maple_py_database_url is None:
        raise ValueError("Configure MAPLE_PY_DATABASE_URL")
    db = create_database(postgres_url(settings.maple_py_database_url, "maple_py"))
    try:
        with db.engine.begin() as connection:
            connection.exec_driver_sql("SET TRANSACTION READ ONLY")
            contexts = select_methods(
                load_contexts(connection, args.notice_id), args.method_id
            )
    finally:
        db.close()
    if not args.execute:
        append(
            args.output / "plan.jsonl",
            {
                "methods": [
                    {
                        "method_id": c["method_id"],
                        "notice_id": c["notice_id"],
                        "has_summary": c["has_summary"],
                        **prepare_input(c),
                    }
                    for c in contexts
                ]
            },
        )
        return
    from app.player_qa import Generator, RateLimiter
    from app.qa_models import configured_models

    models, interval = configured_models("gemini")
    run = SummaryRun(
        args.output,
        run_identity(contexts, [[p, n] for p, n, _ in models], interval),
        resume=args.resume,
        prompt_reason=args.prompt_reason,
    )
    status = run.generate(contexts, Generator(models, limiter=RateLimiter(interval)))
    from app.model_call_import import auto_import

    auto_import(args.output, "摘要產生")
    print(status)
    if status != "complete":
        raise SystemExit(2)


if __name__ == "__main__":
    main()
