"""Prepare a reproducible issue08-only trial, excluding the 17 org-v1 notices."""

import argparse
import random
import re
from datetime import datetime
from pathlib import Path

from app.organization_eval import NOW, frozen_sources
from app.row_builder import build_rows
from app.rule_splitting import split_notice
from app.summary_content import prepare_input
from app.summary_generate import SummaryRun, append, run_identity
from app.summary_sources import contexts_from_rows


def trial_pool():
    backup, excluded = frozen_sources()
    forbidden = {r["id"] for r in excluded}
    entries = backup.json("discovery.json")["entries"]
    notices, snapshots, items = {}, {}, []
    for nid, entry in entries.items():
        if (
            nid in forbidden
            or entry.get("kind") != "version"
            or not entry.get("snapshot")
        ):
            continue
        notice = {**{k: entry[k] for k in ("title", "url", "kind")}, "id": nid}
        name = entry["snapshot"]
        split = split_notice(notice, backup.text(name), "v2")
        if not split:
            continue
        notices[nid] = notice
        snapshots[name] = {
            "notice_id": nid,
            "html": backup.files[name],
            "captured_at": datetime.fromisoformat(NOW),
        }
        for item in split:
            item["discoverySnapshot"] = name
        items.extend(split)
    rows, _ = build_rows(
        notices=notices,
        snapshot_data=snapshots,
        items=items,
        comparison_time=datetime.fromisoformat(NOW),
    )
    contexts = contexts_from_rows(
        *(
            list(rows[name].values())
            for name in (
                "notices",
                "activities",
                "activity_versions",
                "methods",
                "method_blocks",
                "original_blocks",
            )
        )
    )
    assert not forbidden & {c["notice_id"] for c in contexts}
    return contexts


def choose_trial(contexts, count=10, *, revision=1):
    if revision == 3:
        selected = []
        for title, name in (
            ("【變身燃燒：露希妲】", "夢境禮物"),
            ("星夜馬戲團in墮落城市", "設計師優惠"),
            ("星夜馬戲團in墮落城市", "慶典裝飾技能"),
        ):
            matches = [
                c
                for c in contexts
                if c["notice_title"] == title and c["method_name"] == name
            ]
            if len(matches) != 1:
                raise ValueError(f"Expected one third-trial method: {name}")
            selected.append(matches[0])
        return selected, {"revision": 3}
    values = sorted(contexts, key=lambda c: (c["notice_id"], c["method_id"]))
    random.Random(37).shuffle(values)
    selected = []
    checks = {
        "image_only": lambda c: (
            prepare_input(c)["no_text"] and prepare_input(c)["has_images"]
        ),
        "table": lambda c: any(b["kind"] == "table" for b in c["blocks"]),
        "limits": lambda c: any(
            re.search(r"每.{0,12}(?:次|個|帳號)|限制|一週", b["text"])
            for b in c["blocks"]
        ),
        "payment": lambda c: any(
            re.search(r"楓幣|點數|購買|付費|費用", b["text"]) for b in c["blocks"]
        ),
    }
    coverage = {}
    for name, check in checks.items():
        candidate = next((c for c in values if check(c)), None)
        if candidate is None:
            raise ValueError(f"Trial pool lacks required coverage: {name}")
        coverage[name] = candidate["method_id"]
        if candidate not in selected:
            selected.append(candidate)
    selected.extend(c for c in values if c not in selected)
    selected = selected[:count]
    if revision == 2:
        for title, name in (
            ("星夜馬戲團in墮落城市", "消除壓力！"),
            ("星夜馬戲團in墮落城市", "搖滾音樂節幸運箱"),
            ("【楓之谷學院】", "學分"),
            ("【變身燃燒：露希妲】", "露希妲之夢"),
        ):
            matches = [
                c
                for c in contexts
                if c["notice_title"] == title and c["method_name"] == name
            ]
            if len(matches) != 1 or matches[0] in selected:
                raise ValueError(
                    f"Expected one additional trial method: {title} / {name}"
                )
            selected.append(matches[0])
        coverage["revision"] = 2
    elif revision != 1:
        raise ValueError("Unknown trial revision")
    return selected, coverage


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--prompt-reason")
    parser.add_argument("--revision", type=int, choices=[1, 2, 3], default=1)
    args = parser.parse_args(argv)
    contexts, coverage = choose_trial(trial_pool(), revision=args.revision)
    if not args.execute:
        append(
            args.output / "plan.jsonl",
            {"seed": 37, "coverage": coverage, "contexts": contexts},
        )
        print(
            {
                "methods": len(contexts),
                "notices": len({c["notice_id"] for c in contexts}),
                "coverage": coverage,
            }
        )
        return
    from app.player_qa import Generator, RateLimiter
    from app.qa_models import configured_models

    models, interval = configured_models("gemini")
    identity = run_identity(contexts, [[p, n] for p, n, _ in models], interval)
    run = SummaryRun(
        args.output, identity, resume=args.resume, prompt_reason=args.prompt_reason
    )
    status = run.generate(contexts, Generator(models, limiter=RateLimiter(interval)))
    from app.model_call_import import auto_import

    auto_import(args.output, "摘要試跑")
    print(status)
    if status != "complete":
        raise SystemExit(2)


if __name__ == "__main__":
    main()
