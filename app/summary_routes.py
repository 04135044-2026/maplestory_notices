"""Private summary inventory and explicit review commands."""

from difflib import unified_diff
from pathlib import Path
from typing import Annotated

import sqlalchemy as sa
from fastapi import Depends, HTTPException, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy.engine import Connection

from app import models as m
from app import summary_jobs as jobs
from app.summary_review import apply_selected, reject
from app.writes import require_private_page, require_write, watch_form


def changed_lines(old, new):
    def lines(value):
        return [
            line.replace("〔同格〕", "")
            for b in value["blocks"]
            for line in b["text"].splitlines()
        ]

    edits = unified_diff(lines(old), lines(new), n=0, lineterm="")
    return "\n".join(
        line[0] + " " + line[1:]
        for line in edits
        if line.startswith(("-", "+")) and not line.startswith(("---", "+++"))
    )


def fact_groups(facts):
    order = [
        "overview",
        "eligibility",
        "condition",
        "schedule",
        "steps",
        "limits",
        "reward",
        "rewardQuantity",
        "rewardChance",
        "unit",
        "payment",
        "costs",
        "uncertain",
    ]
    kinds = dict.fromkeys(order + [f["kind"] for f in facts])
    return [
        (kind, rows)
        for kind in kinds
        if (rows := [f for f in facts if f["kind"] == kind])
    ]


def summary_transactions(request: Request):
    engine = request.app.state.database.engine
    if engine is None:
        raise HTTPException(503, "資料庫尚未設定")
    return engine.begin


def install_summaries(app, templates, clock, connection_dependency):
    private = [Depends(require_private_page)]

    @app.get("/summary-review.js")
    def review_script():
        return Response(
            (Path(__file__).parent / "static/summary-review.js").read_text(
                encoding="utf-8"
            ),
            media_type="text/javascript",
        )

    @app.get("/summaries", dependencies=private)
    def home(
        request: Request,
        connection: Annotated[Connection, Depends(connection_dependency)],
    ):
        if connection is None or not jobs.available(connection):
            raise HTTPException(503, "摘要功能尚未啟用")
        items = jobs.inventory(connection)
        notices = {}
        for item in items:
            notices.setdefault(item["notice_id"], []).append(item)
        work = list(
            connection.execute(
                sa.select(m.summary_jobs).order_by(
                    m.summary_jobs.c.created_at.desc(), m.summary_jobs.c.id
                )
            ).mappings()
        )
        titles = dict(
            connection.execute(sa.select(m.notices.c.id, m.notices.c.title)).all()
        )
        draft_rows = list(connection.execute(sa.select(m.summary_drafts)).mappings())
        work = [
            {
                **j,
                "title": titles.get(j["notice_id"], "公告"),
                "failures": sum(
                    d["status"] == "failed" and d["record"].get("terminal", False)
                    for d in draft_rows
                    if d["job_id"] == j["id"]
                ),
            }
            for j in work
            if j["status"] != "done"
            or any(
                d["status"] in {"ready", "failed"}
                for d in draft_rows
                if d["job_id"] == j["id"]
            )
        ]
        pending = {}
        generate = {}
        unnecessary = []
        for item in items:
            if item["category"] == "not_needed":
                unnecessary.append(item)
            else:
                target = pending if item["category"] == "pending_review" else generate
                target.setdefault(item["notice_id"], []).append(item)
        checks = dict(
            connection.execute(
                sa.select(m.summary_drafts.c.id, m.summary_drafts.c.checks)
            ).all()
        )
        return templates.TemplateResponse(
            request=request,
            name="summaries.html",
            context={
                "notices": notices,
                "pending": pending,
                "generate": generate,
                "unnecessary": unnecessary,
                "checks": checks,
                "work": work,
                "items": items,
            },
        )

    @app.get("/summaries/{job_id}", dependencies=private)
    def review(
        request: Request,
        job_id: str,
        connection: Annotated[Connection, Depends(connection_dependency)],
    ):
        state = jobs.progress(connection, job_id)
        if state is None:
            raise HTTPException(404, "找不到這個工作")
        # Only current reviewable results appear; historical results remain stored.
        drafts = [
            dict(d)
            for d in connection.execute(
                sa.select(m.summary_drafts).where(
                    m.summary_drafts.c.context["notice_id"].astext
                    == state["notice_id"],
                    m.summary_drafts.c.status.in_(["ready", "failed", "rejected"]),
                )
            ).mappings()
        ]
        previous = {}
        for row in connection.execute(
            sa.select(m.method_summaries).order_by(
                m.method_summaries.c.created_at, m.method_summaries.c.id
            )
        ).mappings():
            previous[row["method_id"]] = row["input"]
        for draft in drafts:
            blocks = draft["context"]["blocks"]
            draft["numbers"] = {b["id"]: i + 1 for i, b in enumerate(blocks)}
            own = [
                b
                for b in blocks
                if b["id"] in draft["context"].get("own_source_ids", [])
            ]
            # Own evidence keeps announcement order, including its leading title.
            draft["start_source"] = own[0]["id"] if own else ""
            old = previous.get(draft["method_id"])
            draft["diff"] = changed_lines(old, draft["record"]["input"]) if old else ""
            draft["fact_groups"] = fact_groups(draft["record"].get("facts", []))
            draft["hints"] = []
            for check in draft["checks"]:
                text = check["label"]
                if "values" in check:
                    text += "「" + "、".join(check["values"]) + "」"
                if "fact_index" in check:
                    text += (
                        "：「"
                        + draft["record"]["facts"][check["fact_index"]]["text"]
                        + "」"
                    )
                if "block_id" in check:
                    text += (
                        "：「"
                        + next(
                            (b["text"] for b in blocks if b["id"] == check["block_id"]),
                            "",
                        )
                        + "」"
                    )
                draft["hints"].append(text)
        drafts.sort(key=lambda d: (not bool(d["checks"]), d["context"]["method_name"]))
        title = connection.scalar(
            sa.select(m.notices.c.title).where(m.notices.c.id == state["notice_id"])
        )
        return templates.TemplateResponse(
            request=request,
            name="summary_review.html",
            context={
                "job": state,
                "notice_title": title,
                "attention": sum(bool(d["checks"]) for d in drafts),
                "drafts": drafts,
            },
        )

    @app.post("/summaries/action", dependencies=[*private, Depends(require_write)])
    def action(
        request: Request,
        form: Annotated[dict, Depends(watch_form)],
        transactions: Annotated[object, Depends(summary_transactions)],
    ):
        if set(form) - {"action", "id", "draft"} or any(
            len(v) != 1 for k, v in form.items() if k != "draft"
        ):
            raise HTTPException(422, "表單欄位重複或無效")
        operation, ident = form.get("action", [""])[0], form.get("id", [""])[0]
        try:
            with transactions() as connection:
                if operation == "submit":
                    ident = jobs.submit(connection, ident, clock())
                elif operation == "stop":
                    jobs.stop(connection, ident, clock())
                elif operation == "resume":
                    ident = jobs.resume(connection, ident, clock())
                elif operation == "regenerate":
                    ident = jobs.regenerate(connection, ident, clock())
                elif operation == "reject":
                    reject(connection, ident)
                    return RedirectResponse("/summaries", status_code=303)
                elif operation == "apply":
                    results = apply_selected(connection, form.get("draft", []), clock())
                    return templates.TemplateResponse(
                        request=request,
                        name="summary_applied.html",
                        context={"results": results},
                    )
                else:
                    raise ValueError("請選擇有效的操作")
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        if operation in {"submit", "resume", "regenerate"} and app.state.summary_worker:
            app.state.summary_worker.enqueue()
        return RedirectResponse("/summaries/" + ident, status_code=303)
