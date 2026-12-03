"""Run a frozen evaluation through an application-neutral HTTP JSON contract."""

import argparse
import hashlib
import json
import sys
import time
from contextlib import nullcontext
from datetime import UTC, datetime
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from scoring import score_answer, score_pipeline, score_search, summarize


def digest(data):
    return hashlib.sha256(data).hexdigest()


def request_json(base_url, path, payload=None, *, timeout=300):
    data = (
        json.dumps(payload, ensure_ascii=False).encode()
        if payload is not None
        else None
    )
    req = Request(
        base_url.rstrip("/") + path,
        data=data,
        headers={"Content-Type": "application/json", "Accept": "application/json"},
    )
    with urlopen(req, timeout=timeout) as response:
        return json.load(response)


def load_questions(path, expected_hash=None, pipeline=False):
    raw = path.read_bytes()
    actual_hash = digest(raw)
    if expected_hash and actual_hash != expected_hash.lower():
        raise ValueError("Question SHA-256 differs from the frozen version")
    questions = [
        json.loads(line)
        for line in raw.decode("utf-8-sig").splitlines()
        if line.strip()
    ]
    if pipeline:
        questions = [
            {
                **q,
                "level": "pipeline",
                **{
                    key: q.get(key, [])
                    for key in (
                        "expected_method_ids",
                        "expected_activity_ids",
                        "expected_source_ids",
                    )
                },
            }
            for q in questions
            if q["level"] == "search" or q["id"].startswith("h")
        ]
    seen = set()
    for q in questions:
        if (
            q["id"] in seen
            or q["level"] not in ("search", "answer", "pipeline")
            or type(q["answerable"]) is not bool
        ):
            raise ValueError("Invalid question identity, level, or answerability")
        seen.add(q["id"])
        for key in (
            "expected_method_ids",
            "expected_activity_ids",
            "expected_source_ids",
        ):
            if not isinstance(q[key], list) or any(
                not isinstance(value, str) for value in q[key]
            ):
                raise ValueError("Expected IDs must be lists of strings")
        if q["level"] == "search" and q["answerable"] and not q["expected_method_ids"]:
            raise ValueError("Answerable search question has no expected methods")
        if q["level"] == "answer" and len(q["expected_activity_ids"]) != 1:
            raise ValueError("Answer questions need exactly one activity context")
    return questions, actual_hash


def evaluate(args):
    all_questions, question_hash = load_questions(
        args.questions, args.questions_sha256, args.level == "pipeline"
    )
    level = args.level
    questions = [q for q in all_questions if level == "all" or q["level"] == level]
    if not questions and level != "organization":
        raise ValueError("No questions match the selected level")
    if level == "search" and args.organization == "rerun":
        raise ValueError(
            "Search-only evaluation must not rerun organization generation"
        )
    info = request_json(args.base_url, "/eval/info")
    info.pop("trace", None)
    if info.get("schema_version") != 1:
        raise ValueError("Unsupported HTTP evaluation contract")
    if info.get("ollama_available") is not True:
        raise RuntimeError("Ollama is unavailable; stop and ask the maintainer")
    if args.snapshot_sha256 and info["snapshot_sha256"] != args.snapshot_sha256.lower():
        raise ValueError("System snapshot SHA-256 differs from the frozen version")
    if args.fixed_now and info["fixed_now"] != args.fixed_now:
        raise ValueError("System evaluation clock differs from the requested clock")
    identity_keys = (
        "schema_version",
        "system",
        "node_version",
        "snapshot_sha256",
        "fixed_now",
        "provider",
        "model",
        "embedding_model",
        "organization_baseline",
        "parity",
        "implementation_sha256",
        "generation_enabled",
        "candidate_pools",
    )
    scorer_files = ("run.py", "scoring.py", "uv.lock")
    scorer_hash = digest(
        b"".join(
            name.encode() + b"\0" + Path(__file__).with_name(name).read_bytes()
            for name in scorer_files
        )
    )
    signature = {
        "questions_sha256": question_hash,
        "system": {key: info.get(key) for key in identity_keys},
        "modes": args.modes,
        "organization": args.organization,
        "scorer_sha256": scorer_hash,
        "level": level,
    }
    args.output.mkdir(parents=True, exist_ok=True)
    config_path, detail_path = (
        args.output / "configuration.json",
        args.output / "details.jsonl",
    )
    details = []
    if config_path.exists():
        if not args.resume:
            raise ValueError(
                "Output directory already contains a run; "
                "use a new directory or --resume"
            )
        if json.loads(config_path.read_text(encoding="utf-8")) != signature:
            raise ValueError("Cannot resume a run with changed configuration")
        if detail_path.exists():
            details = [
                json.loads(line)
                for line in detail_path.read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
    else:
        config_path.write_text(
            json.dumps(signature, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    recovery = None
    if getattr(args, "qa_recovery", False):
        from qa_recovery import Recovery

        recovery = Recovery(args.output, details, getattr(args, "quota_guard", None))
    completed = {(d["id"], d["mode"]) for d in details}
    stopped = False
    with (
        nullcontext(None) if recovery else detail_path.open("a", encoding="utf-8")
    ) as stream:
        for task_index, q in enumerate(questions * (3 if recovery else 1)):
            modes = args.modes if q["level"] == "search" else [q["level"]]
            for mode in modes:
                previous = recovery.previous((q["id"], mode)) if recovery else None
                if recovery:
                    if previous is not None and (
                        previous in recovery.pending or not recovery.eligible(previous)
                    ):
                        continue
                elif (q["id"], mode) in completed:
                    continue
                payload = {"question": q["question"]}
                if mode == "answer":
                    payload["activity_id"] = q["expected_activity_ids"][0]
                elif mode != "pipeline":
                    payload["mode"] = mode
                started = time.perf_counter()
                response, error = {}, None
                try:
                    endpoint = {
                        "answer": "/eval/answer",
                        "pipeline": "/eval/pipeline",
                    }.get(mode, "/eval/search")
                    if info.get("system") == "python-player-qa":
                        response = request_json(
                            args.base_url, endpoint, payload, timeout=1800
                        )
                    else:
                        response = request_json(args.base_url, endpoint, payload)
                    if mode in ("answer", "pipeline"):
                        if type(
                            response.get("incomplete")
                        ) is not bool or not isinstance(response.get("facts"), list):
                            raise ValueError("Invalid answer response")
                    elif not isinstance(response.get("results"), list):
                        raise ValueError("Invalid search response")
                except HTTPError as exc:
                    try:
                        response = json.load(exc)
                    except (ValueError, UnicodeError):
                        response = {}
                    error = {
                        "http_status": exc.code,
                        "code": response.get("error", {}).get("code", "HTTP_ERROR"),
                    }
                except (URLError, TimeoutError, ValueError) as exc:
                    error = {"code": type(exc).__name__, "message": str(exc)}
                scored = (
                    score_pipeline(q, response, error)
                    if mode == "pipeline"
                    else score_answer(q, response, error)
                    if mode == "answer"
                    else score_search(q, response, error)
                )
                detail = {
                    "id": q["id"],
                    "question": q["question"],
                    "type": q["type"],
                    "system_namespace": info.get("namespace"),
                    "level": q["level"],
                    "mode": mode,
                    "answerable": q["answerable"],
                    "expected_method_ids": q["expected_method_ids"],
                    "expected_activity_ids": q["expected_activity_ids"],
                    "expected_source_ids": q["expected_source_ids"],
                    "response": response,
                    "score": scored,
                    "error": error,
                    "elapsed_seconds": time.perf_counter() - started,
                }
                if recovery:
                    detail["implementation_sha256"] = info.get("implementation_sha256")
                    detail["recovery_round"] = (
                        previous.get("recovery_round", 0) + 1 if previous else 0
                    )
                    recovery.accept(detail)
                    if recovery.stopped:
                        stopped = True
                        break
                else:
                    details.append(detail)
                    stream.write(json.dumps(detail, ensure_ascii=False) + "\n")
                    stream.flush()
                progress = {"id": q["id"], "mode": mode, "error": error}
                if mode in ("answer", "pipeline"):
                    progress["source_id_precision"] = scored["source_id_precision"]
                elif q["answerable"]:
                    progress.update(scored["method"])
                print(json.dumps(progress, ensure_ascii=False), flush=True)
                if error and error.get("code") == "OLLAMA_UNAVAILABLE":
                    stopped = True
                    break
            if stopped:
                break
            if recovery and (task_index + 1) % len(questions) == 0:
                recovery.flush()
    if recovery and not stopped:
        recovery.flush()
    organization = (
        info.get("organization_baseline") if args.organization == "reuse" else None
    )
    if args.organization == "rerun" and not stopped:
        organized = []
        for source in info["organization_sources"]:
            organized.append(
                request_json(
                    args.base_url, "/eval/organize", {"source_id": source["id"]},
                    timeout=86400,
                )
            )
        organization = {
            "mode": "rerun",
            "details": organized,
            "counts": {
                state: sum(row["state"] == state for row in organized)
                for state in ("complete", "partial", "failed")
            },
            "timeouts": sum(row.get("timed_out", False) for row in organized),
        }
    report = {
        "schema_version": 1,
        "created_at": datetime.now(UTC).isoformat(),
        "questions_sha256": question_hash,
        "question_count": len(questions),
        "dataset_question_count": len(all_questions),
        "selected_level": level,
        "scorer_sha256": scorer_hash,
        "system": info,
        "complete": not stopped
        and len(details)
        == sum(len(args.modes) if q["level"] == "search" else 1 for q in questions),
        "completed_requests": len(details),
        "metrics": summarize(details),
        "organization": organization,
    }
    (args.output / "report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(
        json.dumps(
            {
                "complete": report["complete"],
                "metrics": report["metrics"],
                "organization": organization,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 2 if stopped else 1 if any(d.get("error") for d in details) else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument(
        "--questions", type=Path, default=Path(__file__).with_name("questions.jsonl")
    )
    parser.add_argument("--questions-sha256")
    parser.add_argument("--snapshot-sha256")
    parser.add_argument("--fixed-now")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--modes",
        nargs="+",
        choices=["keyword", "vector", "semantic", "vector-all"],
        default=["keyword", "vector", "semantic"],
    )
    parser.add_argument(
        "--level", choices=["all", "search", "answer", "pipeline", "organization"], default="all"
    )
    parser.add_argument(
        "--organization", choices=["reuse", "rerun", "skip"], default="reuse"
    )
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()
    try:
        return evaluate(args)
    except (ValueError, RuntimeError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
