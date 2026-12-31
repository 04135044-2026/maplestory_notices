"""Read-only projections for the maintainer's dashboard."""

import logging
from collections import Counter, defaultdict
from datetime import timedelta
from pathlib import Path
from typing import Annotated

import sqlalchemy as sa
from fastapi import Depends, Request
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy.engine import Connection

from app import image_routes, image_rules, reward_class_page, summary_jobs
from app import models as m
from app.hidden_notice_actions import hidden_notice_view
from app.images import official_image_url
from app.notice_schedule import TAIPEI
from app.routine_ui import pending
from app.search import dashboard_activities
from app.unmatched_notices import unmatched_view
from app.writes import require_private_page

log = logging.getLogger(__name__)


def task(area, title, names, unit, effect, href, action):
    return dict(
        area=area,
        title=title,
        names=names,
        unit=unit,
        effect=effect,
        href=href,
        action=action,
    )


def display_time(value, now):
    if value is None:
        return "尚無紀錄"
    local = value.astimezone(TAIPEI)
    days = (local.date() - now.astimezone(TAIPEI).date()).days
    day = {-1: "昨天", 0: "今天", 1: "明天"}.get(days, local.strftime("%Y/%m/%d"))
    return f"{day} {local:%H:%M}"


def notice_work(c, state, now):
    jobs = m.notice_jobs
    rows = list(
        c.execute(
            sa.select(jobs.c.state, jobs.c.updated_at, m.notices.c.title)
            .join(m.notices, m.notices.c.id == jobs.c.notice_id)
            .where(jobs.c.state != "removed")
            .order_by(jobs.c.updated_at.desc())
        ).mappings()
    )
    failures = [r["title"] for r in rows if r["state"] == "failed"]
    pending = sum(r["state"] == "pending" for r in rows)
    active = bool(getattr(state.discovery_worker, "current", None))
    last = next((r for r in rows if r["state"] != "pending"), None)
    result = display_time(last["updated_at"] if last else None, now)
    if last:
        result += " 處理失敗" if last["state"] == "failed" else " 已處理"
    status = "正常" if state.discovery_worker else "未啟用"
    if active or (pending and state.discovery_worker):
        status = "處理中"
    elif failures:
        status = "失敗"
    return failures, (
        "處理公告內容",
        status,
        result,
        "有新公告時自動處理" if state.discovery_worker else "手動啟動",
    )


def failed_summaries(c, rows):
    needed = {
        row["method_id"]: row["notice_title"]
        for row in rows
        if row["category"] in {"official_updated", "not_generated"}
    }
    if not needed:
        return []
    jobs, drafts = m.summary_jobs, m.summary_drafts
    latest = {}
    completed = set()

    def record(method_id, when, failed):
        # A successful retry supersedes earlier failures even if later rejected.
        if method_id not in latest or when > latest[method_id][0]:
            latest[method_id] = (when, failed)

    for job_id, method_id, status, terminal, created_at in c.execute(
        sa.select(
            drafts.c.job_id,
            drafts.c.method_id,
            drafts.c.status,
            drafts.c.record["terminal"].as_boolean(),
            drafts.c.created_at,
        ).where(drafts.c.method_id.in_(needed))
    ):
        if status != "attempt":
            completed.add((job_id, method_id))
        if terminal and status != "superseded":
            record(method_id, created_at, status == "failed")

    for job_id, contexts, updated_at in c.execute(
        sa.select(jobs.c.id, jobs.c.contexts, jobs.c.updated_at).where(
            jobs.c.status.in_(["stopped", "interrupted", "failed"])
        )
    ):
        for context in contexts:
            method_id = context["method_id"]
            if method_id in needed and (job_id, method_id) not in completed:
                record(method_id, updated_at, True)
    return sorted(
        {needed[method_id] for method_id, (_, failed) in latest.items() if failed}
    )


def summary_tasks(c):
    by_category = defaultdict(dict)
    rows = summary_jobs.inventory(c)
    for row in rows:
        by_category[row["category"]][row["notice_id"]] = row["notice_title"]
    generate = by_category["official_updated"] | by_category["not_generated"]
    return [
        task(
            "摘要",
            "產生失敗或停住",
            failed_summaries(c, rows),
            "篇",
            "未完成的方法會繼續顯示官方原文。",
            "/summaries#work",
            "查看進度",
        ),
        task(
            "摘要",
            "待審查",
            list(by_category["pending_review"].values()),
            "篇",
            "審查通過後，草稿才會顯示在活動頁。",
            "/summaries#pending",
            "審查草稿",
        ),
        task(
            "摘要",
            "可以產生摘要",
            list(generate.values()),
            "篇",
            "官方已更新或尚未產生摘要，活動頁會顯示官方原文。",
            "/summaries#generate",
            "產生草稿",
        ),
    ]


def reward_tasks(c):
    rows = reward_class_page.inventory(c).values()
    return [
        task(
            "獎勵",
            "分類待確認",
            [r["name"] for r in rows if r["uncertain"]],
            "個",
            "分類可能有誤，會影響依類別尋找獎勵。",
            "/rewards/classes?uncertain=1#reward-classes",
            "確認分類",
        ),
        task(
            "獎勵",
            "尚未分類",
            [r["name"] for r in rows if r["unclassified"]],
            "個",
            "這些名稱仍沿用舊規則分類。",
            "/rewards/classes?unclassified=1#reward-classes",
            "進行分類",
        ),
    ]


def image_tasks(c, scope, now):
    if not image_routes.available(c):
        raise ValueError("Image review unavailable")
    mapping = dict(c.execute(sa.select(image_routes.urls)).all())
    reviews = set(c.scalars(sa.select(image_routes.versions.c.sha256).distinct()))
    active = {mapping[url] for url in scope if url in mapping}
    images = image_routes.images
    drafts = {
        r["sha256"]: r
        for r in c.execute(
            sa.select(images).where(images.c.sha256.in_(active))
        ).mappings()
    }
    groups = defaultdict(list)
    seen = set()
    for url in scope:
        sha = mapping.get(url)
        if sha and sha in seen:
            continue
        seen.add(sha)
        draft = drafts.get(sha)
        sources = getattr(scope, "sources", {}).get(url, [])
        name = "、".join(s["title"] for s in sources) or "活動圖片"
        if not draft or not draft["classification"]:
            groups["new"].append(name)
            continue
        classification = draft["classification"]
        name = classification.get("data", {}).get("title") or name
        group = image_routes.reading_group(draft)
        if classification.get("pending"):
            groups["pending"].append(name)
        if image_rules.conflict(classification):
            groups["conflict"].append(name)
        if sha not in reviews:
            if draft["claude"] or draft["codex"]:
                groups["review"].append(name)
            elif group == "text":
                groups["read"].append(name)
    work = image_routes.visible_jobs(c)
    stopped = []
    labels = {"classify": "分類", "reclassify": "重新分類", "read": "讀取文字"}
    status, last = "正常", "尚無紀錄"
    reported = False
    for job in work:
        errors = sum(
            1
            for url, result in job["results"].items()
            if result.get("error") and official_image_url(url)
        )
        running = job["status"] in {"queued", "running"}
        failed = (
            job["status"] in {"paused", "stopped", "interrupted", "failed"} or errors
        )
        stamp = display_time(job["updated_at"], now)
        if failed and not running:
            result = f"{errors} 張失敗" if errors else "已停止"
            stopped.append(f"{labels[job['operation']]} · {stamp} · {result}")
        if job["operation"] != "read" and not reported:
            reported = True
            if running:
                status = "處理中"
            elif failed:
                status = "失敗"
            last = stamp + f" 已檢查 {job['cursor']} 張"
    return [
        task(
            "圖片",
            "工作停住或失敗",
            stopped,
            "項",
            "部分圖片還沒處理完，請檢查進度後繼續。",
            "/image-text#work",
            "查看工作",
        ),
        task(
            "圖片",
            "新圖片尚未分類",
            groups["new"],
            "張",
            "圖片還沒放到對應分組。",
            "/image-text#work",
            "檢查新圖片",
        ),
        task(
            "圖片",
            "分組待確認",
            groups["pending"],
            "張",
            "圖片可能放錯位置或顯示錯誤名稱。",
            "/image-text#pending",
            "確認分組",
        ),
        task(
            "圖片",
            "分類規則衝突",
            groups["conflict"],
            "張",
            "下次分類時可能再遇到相同的分組問題。",
            "/image-text#conflict",
            "查看規則",
        ),
        task(
            "圖片",
            "辨識文字組還沒讀取",
            groups["read"],
            "張",
            "搜尋和問答還找不到圖中的文字。",
            "/image-text#text",
            "讀取文字",
        ),
        task(
            "圖片",
            "讀完待核對",
            groups["review"],
            "張",
            "核對前，搜尋和問答不會使用這些文字。",
            "/image-text#review",
            "核對圖片",
        ),
    ], ("圖片分類", status, last, "按「檢查新圖片」時執行")


def scheduled(view, now):
    enabled = view["enabled"]
    failure = view["failure"]
    last = display_time(view["last_success"], now)
    if failure:
        last = "最近檢查失敗，上次成功 " + last
    next_at = view["next_check_at"]
    return (
        "檢查官方公告",
        "未啟用" if not enabled else "失敗" if failure else "正常",
        last,
        ("下次 " + display_time(next_at, now) if next_at else "尚未排程")
        + ("，會自動再試，不用處理" if failure and enabled else ""),
    )


def discord(view, now):
    enabled = view["enabled"]
    error = view["last_error"] or any(r["state"] == "failed" for r in view["records"])
    pending = any(r["state"] == "pending" for r in view["records"])
    retry = view["last_error"] or any(
        r["state"] == "pending" and r.get("last_error") for r in view["records"]
    )
    error = error or retry
    last = view["last_check_at"]
    next_at = view["next_check_at"]
    if enabled and last and not next_at:
        next_at = last + timedelta(minutes=view["interval_minutes"])
    return (
        "Discord 通知",
        "未啟用"
        if not enabled
        else "失敗"
        if error
        else "處理中"
        if pending
        else "正常",
        display_time(last, now) + (" 通知失敗" if error else " 已檢查" if last else ""),
        ("下次 " + display_time(next_at, now) if next_at else "尚未排程")
        + ("，會自動再試，不用處理" if retry and enabled else ""),
    )


def overview(c, state, now):
    tasks, errors, automatic = [], [], []

    def read(area, load, default):
        if c is not None:
            try:
                with c.begin_nested():
                    return load()
            except Exception:
                log.exception("Dashboard read failed for %s", area)
        errors.append(area)
        return default

    def auto(name, load):
        automatic.append(read(name, load, (name, "暫時無法讀取", "", "")))

    rows = read("活動日期", lambda: dashboard_activities(c, now), [])
    unmatched = read(
        "公告", lambda: [r["title"] for r in unmatched_view(c, titles_only=True)], []
    )
    hidden = read(
        "公告",
        lambda: [
            r["title"]
            for r in hidden_notice_view(c, now, rows=rows)["navigation_candidates"]
        ],
        [],
    )
    failures, work = read(
        "公告",
        lambda: notice_work(c, state, now),
        ([], ("處理公告內容", "暫時無法讀取", "", "")),
    )
    tasks.extend(
        [
            task(
                "公告",
                "未找到對應活動",
                unmatched,
                "篇",
                "異動內容不會顯示在對應的活動頁。",
                "/discover#unmatched-title",
                "比對公告",
            ),
            task(
                "公告",
                "官網列表沒有的公告",
                hidden,
                "篇",
                "未匯入的活動不會出現在網站上。",
                "/discover#hidden",
                "挑選公告",
            ),
            task(
                "公告",
                "處理失敗",
                failures,
                "篇",
                "網站可能缺少活動或保留舊內容。",
                "/discover#failures",
                "查看失敗",
            ),
        ]
    )
    conflicts, reviews = read("活動日期", lambda: pending(c, now), ([], []))
    for title, links, effect in (
        ("官方日期不一致", conflicts, "目前先用活動頁的時間，請選一個。"),
        ("官方改了日期", reviews, "目前仍用你確認的時間，請重新核對。"),
    ):
        if links:
            tasks.append(
                task(
                    "活動日期", title, links, "個", effect, links[0]["href"], "核對時間"
                )
            )
    tasks.extend(read("摘要", lambda: summary_tasks(c), []))
    pictures, classification = read(
        "圖片",
        lambda: image_tasks(c, image_routes.inventory(c, now, rows=rows), now),
        ([], ("圖片分類", "暫時無法讀取", "", "")),
    )
    tasks.extend(pictures)
    tasks.extend(read("獎勵", lambda: reward_tasks(c), []))
    auto("檢查官方公告", lambda: scheduled(state.notice_schedule.view(c, now), now))
    auto("Discord 通知", lambda: discord(state.notice_alerts.view(c), now))
    automatic.extend([work, classification])
    visible = [t for t in tasks if t["names"]]
    counts = Counter(t["area"] for t in visible)
    for area in errors:
        counts[area] = "?"
    if "活動日期" in errors:
        counts["圖片"] = counts["公告"] = "?"
    counts["total"] = "?" if errors else len(visible)
    return dict(
        tasks=visible,
        counts=dict(counts),
        errors=list(dict.fromkeys(errors)),
        automatic=automatic,
    )


def install_dashboard(app, templates, clock, connection_dependency):
    private = [Depends(require_private_page)]

    @app.get("/admin", dependencies=private)
    def dashboard(
        request: Request,
        connection: Annotated[Connection | None, Depends(connection_dependency)],
    ):
        data = overview(connection, request.app.state, clock())
        return templates.TemplateResponse(
            request=request,
            name="dashboard.html",
            context=data,
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/admin.js", dependencies=private)
    def admin_script():
        return FileResponse(
            Path(__file__).parent / "static/admin.js", media_type="text/javascript"
        )

    @app.get("/admin/counts", dependencies=private)
    def counts(
        request: Request,
        connection: Annotated[Connection | None, Depends(connection_dependency)],
    ):
        return JSONResponse(
            overview(connection, request.app.state, clock())["counts"],
            headers={"Cache-Control": "no-store"},
        )
