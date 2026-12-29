"""Explicit, local-only image selection and review commands."""

import hmac
import json
import logging
import secrets
from pathlib import Path
from typing import Annotated

import sqlalchemy as sa
from fastapi import Depends, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response

from app import image_rules
from app import models as m
from app.image_cli import CliFailure
from app.image_jobs import ImageWorker, differences, images, jobs
from app.image_names import context as name_context
from app.image_names import index as name_index
from app.image_names import load_blocks
from app.image_review import (
    FIELDS,
    append,
    available,
    diff_values,
    display_content,
    latest,
    quantity,
    submitted_content,
    urls,
    versions,
)
from app.images import image_urls, official_image_url
from app.reward_classes import CLASSES
from app.search import search_catalog
from app.term_store import load_terms
from app.writes import require_private_page, require_write, urlencoded_form

image_form = urlencoded_form(4 * 1024 * 1024)


def reading_group(draft):
    data = (draft["classification"] or {}).get("data", {})
    return data.get("group") or ("text" if data.get("useful") else "unused")


def difference_label(path):
    fields = {
        "name": "品名",
        "pack": "件數",
        "price": "價格",
        "currency": "貨幣",
        "limit": "剩餘數量",
        "limit_marker": "共用標記",
        "section": "分頁",
        "text": "文字",
        "title": "標題",
        "unreadable": "看不清楚",
        "kind": "類型",
    }
    parts = path.split("/")
    label = fields.get(parts[-1], "內容")
    return (
        f"第 {int(parts[2]) + 1} 件的{label}"
        if len(parts) > 2 and parts[1] == "rows" and parts[2].isdigit()
        else label
    )


class ImageInventory(dict):
    def __init__(self):
        super().__init__()
        self.sources = {}


def inventory_notes(connection, ids):
    current = list(
        connection.execute(
            sa.select(
                m.activities.c.id,
                m.activities.c.title,
                m.notices.c.url.label("official_url"),
                m.activity_versions.c.id.label("version_id"),
                m.activity_versions.c.image_context,
            )
            .join(
                m.activity_versions,
                (m.activities.c.id == m.activity_versions.c.activity_id)
                & (m.activities.c.snapshot_id == m.activity_versions.c.snapshot_id)
                & (
                    m.activities.c.source_fingerprint
                    == m.activity_versions.c.source_fingerprint
                )
                & (
                    m.activities.c.result_fingerprint
                    == m.activity_versions.c.result_fingerprint
                ),
            )
            .join(m.notices, m.activities.c.notice_id == m.notices.c.id)
            .where(m.activities.c.id.in_(ids))
        ).mappings()
    )
    structures = {}
    for row in connection.execute(
        sa.select(
            m.activity_blocks.c.activity_version_id, m.original_blocks.c.structure
        )
        .join(m.original_blocks, m.original_blocks.c.id == m.activity_blocks.c.block_id)
        .where(
            m.activity_blocks.c.activity_version_id.in_(
                [r["version_id"] for r in current]
            )
        )
    ).mappings():
        structures.setdefault(row["activity_version_id"], []).append(row["structure"])
    notes = {}
    for row in current:
        context = row["image_context"]
        candidates = list(context["images"]) + list(context["shop_images"])
        for values in context["method_images"].values():
            candidates.extend(values)
        candidates.extend(image_urls(structures.get(row["version_id"], [])))
        notes[row["id"]] = {
            **row,
            "images": [{"url": u} for u in dict.fromkeys(candidates)],
        }
    return notes


def inventory(connection, now, *, rows=None):
    if rows is None:
        rows = search_catalog(
            connection, now=now, for_display=True, include_watches=False
        )
    ids = dict.fromkeys(r["activity_id"] for r in rows if r["state"] != "已結束")
    result = ImageInventory()

    def collect(value, aid):
        if isinstance(value, dict):
            if official_image_url(value.get("url")):
                result.setdefault(value["url"], aid)
                if source not in result.sources.setdefault(value["url"], []):
                    result.sources[value["url"]].append(source)
            for child in value.values():
                collect(child, aid)
        elif isinstance(value, list):
            for child in value:
                collect(child, aid)

    notes = inventory_notes(connection, ids)
    for aid in ids:
        note = notes[aid]
        source = {
            "id": aid,
            "title": note["title"],
            "official_url": note.get("official_url"),
        }
        collect(note, aid)
    return result


def visible_jobs(connection):
    work = connection.execute(sa.select(jobs).order_by(jobs.c.updated_at.desc()))
    completed_seen = False
    result = []
    for job in work.mappings():
        if job["status"] == "completed":
            if completed_seen:
                continue
            completed_seen = True
        result.append(dict(job))
    return result


def install_images(app, templates, clock, connection_dependency, settings):
    rule_secret = secrets.token_bytes(32)
    app.state.image_worker = (
        ImageWorker(
            app.state.database.engine,
            enabled=settings.image_text_enabled,
            read_only=settings.maple_py_read_only,
        )
        if app.state.database.engine is not None
        else None
    )
    app.state.image_text_enabled = settings.image_text_enabled
    templates.env.globals.update(
        image_quantity=quantity, image_display=display_content, image_fields=FIELDS
    )

    def enabled(request: Request):
        if not request.app.state.image_text_enabled:
            raise HTTPException(403, "圖片文字功能尚未開啟")

    @app.get("/image-review.js")
    def script():
        return Response(
            (Path(__file__).parent / "static/image-review.js").read_text("utf8"),
            media_type="text/javascript",
        )

    @app.get("/image-text", dependencies=[Depends(require_private_page)])
    def home(
        request: Request, connection: Annotated[object, Depends(connection_dependency)]
    ):
        if connection is None or not available(connection):
            return templates.TemplateResponse(
                request=request,
                name="image_text.html",
                context={
                    "cards": [],
                    "work": [],
                    "history": [],
                    "can_edit": False,
                    "running": False,
                },
            )
        request.state.image_review_ready = True
        scope = inventory(connection, clock())
        mapping = dict(connection.execute(sa.select(urls)).all())
        reviews = latest(connection)
        drafts = list(connection.execute(sa.select(images)).mappings())
        name_blocks = name_index(load_blocks(connection, menu=True))
        terms = load_terms(connection)
        appearance = CLASSES["外觀與收藏"]
        categories = {}

        def menu_choices(matching):
            names = dict.fromkeys(
                name
                for url in matching
                for name in name_context(connection, url, name_blocks)["candidates"]
            )
            for name in names:
                if name not in categories:
                    fine = terms.classify(name)["fine"]
                    categories[name] = fine if fine in appearance else None
            return [(name, categories[name]) for name in names]

        cards = []
        for draft in drafts:
            matching = [url for url in scope if mapping.get(url) == draft["sha256"]]
            if not matching:
                continue
            data = [draft[p]["data"] for p in ("claude", "codex") if draft[p]]
            checks = (
                differences(*data)
                if len(data) == 2
                else ["只有一家讀過"]
                if data
                else []
            )
            unreadable = [s for d in data for s in d.get("unreadable", [])]
            review = reviews.get(draft["sha256"])
            cards.append(
                {
                    **draft,
                    "url": matching[0],
                    "activity_id": scope[matching[0]],
                    "sources": list(
                        {
                            v["id"]: v
                            for u in matching
                            for v in getattr(scope, "sources", {}).get(
                                u,
                                [
                                    {
                                        "id": scope[u],
                                        "title": scope[u],
                                        "official_url": None,
                                    }
                                ],
                            )
                        }.values()
                    ),
                    "group": reading_group(draft),
                    "pending": bool((draft["classification"] or {}).get("pending")),
                    "conflict": image_rules.conflict(draft["classification"]),
                    "name_candidates": menu_choices(matching),
                    "checks": [
                        difference_label(p) if p.startswith("/") else p for p in checks
                    ],
                    "check_paths": checks,
                    "diffs": diff_values(data[0], data[1], checks)
                    if len(data) == 2
                    else [],
                    "unreadable": unreadable,
                    "attention": bool(checks or unreadable),
                    "review": review,
                    "content": (review or {}).get("content")
                    or (data[0] if data else None),
                    "outputs": data,
                }
            )
        cards.sort(key=lambda c: (not c["attention"], c["sha256"]))
        work = visible_jobs(connection)
        for job in work:
            job["cursor"] = sum(
                official_image_url(u) for u in job["urls"][: job["cursor"]]
            )
            job["urls"] = [u for u in job["urls"] if official_image_url(u)]
            label = {
                "classify": "檢查新圖片",
                "reclassify": "重新分類",
                "read": "讀取圖片",
            }.get(job["operation"], "圖片工作")
            job["label"] = label
            failures = []
            for url, result in job["results"].items():
                error = result.get("error")
                if not error or not official_image_url(url):
                    continue
                logging.getLogger(__name__).warning(
                    "Image job %s: %s: %s", job["id"], url, error
                )
                sources = getattr(scope, "sources", {}).get(url, [])
                title = "、".join(v["title"] for v in sources) or "活動圖片"
                reason = {
                    "quota": "訂閱用量已用完，請等額度恢復後再試",
                    "login": "尚未登入圖片讀取工具，請先登入",
                    "missing_cli": "圖片讀取工具尚未安裝，請先完成安裝",
                    "timeout": "讀取圖片逾時",
                    "invalid_output": "讀取結果格式不符",
                    "service": "圖片服務暫時無法回應",
                }.get(error, "原因不明")
                if job["status"] == "paused" and job["urls"][job["cursor"] :][:1] == [
                    url
                ]:
                    action = "按「繼續」重試這張圖片"
                elif job["operation"] == "read":
                    action = "稍後重新勾選圖片，再按「讀取勾選的圖片」"
                else:
                    action = "稍後按重新分類"
                failures.append(f"{title}：{reason}，{action}。")
            job["failures"] = failures
            state = "完成" if job["status"] == "completed" else "進度"
            job["summary"] = f"{label}{state}：已檢查 {job['cursor']} 張圖片，" + (
                f"{len(failures)} 張需要處理"
                if failures
                else "全部成功"
                if job["status"] == "completed"
                else "處理中"
                if job["status"] in {"queued", "running"}
                else "已暫停，請按繼續"
            )
        history = list(
            connection.execute(
                sa.select(versions).order_by(versions.c.id.desc())
            ).mappings()
        )
        return templates.TemplateResponse(
            request=request,
            name="image_text.html",
            context={
                "cards": cards,
                "work": work,
                "history": history,
                "can_edit": app.state.image_text_enabled and not app.state.read_only,
                "running": any(j["status"] in {"queued", "running"} for j in work),
                "rules": image_rules.current(connection),
                "rules_editable": image_rules.available(connection),
                "rule_history": list(
                    connection.execute(
                        sa.select(image_rules.versions).order_by(
                            image_rules.versions.c.id.desc()
                        )
                    ).mappings()
                )
                if image_rules.available(connection)
                else [],
            },
        )

    @app.post(
        "/image-text/action", dependencies=[Depends(require_write), Depends(enabled)]
    )
    def action(request: Request, form: Annotated[dict, Depends(image_form)]):
        worker = request.app.state.image_worker
        if worker is None:
            raise HTTPException(503, "資料庫尚未設定")
        worker.allowed()
        command = form.get("action", [""])[0]
        try:
            if command == "rule_preview":
                with worker.engine.connect() as c:
                    if not image_rules.available(c):
                        raise ValueError("請先完成資料庫遷移，再修改規則")
                    base = image_rules.current(c)
                # Model work must never hold a database transaction.
                proposed_rules = image_rules.propose(
                    form["description"][0], base["rules"]
                )

            with worker.engine.begin() as c:
                if not available(c):
                    raise HTTPException(503, "圖片文字資料表尚未建立")
                scope = inventory(c, clock())
                mapping = dict(c.execute(sa.select(urls)).all())
                active = {mapping[u] for u in scope if u in mapping}
                if command in {"rule_preview", "rule_confirm"}:
                    if not image_rules.available(c):
                        raise ValueError("請先完成資料庫遷移，再修改規則")
                    current = image_rules.current(c)
                    if command == "rule_preview":
                        try:
                            if current["id"] != base["id"]:
                                raise ValueError("規則已更新，請重新預覽")
                            proposed = proposed_rules
                        except (CliFailure, ValueError, OSError) as error:
                            logging.getLogger(__name__).warning(
                                "Image rule proposal failed: %s", error
                            )
                            raise ValueError(
                                "規則整理失敗，請稍後再試；目前規則未變更。"
                            ) from None
                        payload = json.dumps(
                            {
                                "base": current["id"],
                                "rules": proposed,
                                "description": form["description"][0],
                            },
                            ensure_ascii=False,
                        )
                        changed = {
                            r["id"] for r in current["rules"] if r not in proposed
                        }
                        affected = [
                            dict(r)
                            for r in c.execute(sa.select(images)).mappings()
                            if r["sha256"] in active
                            and (
                                (r["classification"] or {}).get("applied_rule", {})
                                or {}
                            ).get("id")
                            in changed
                        ]
                        unknown = [
                            dict(r)
                            for r in c.execute(sa.select(images)).mappings()
                            if r["sha256"] in active
                            and not (r["classification"] or {}).get("applied_rule")
                        ]
                        for image in affected + unknown:
                            image["url"] = next(
                                u for u in scope if mapping.get(u) == image["sha256"]
                            )
                            image["activity"] = getattr(scope, "sources", {}).get(
                                image["url"], [{"title": scope[image["url"]]}]
                            )[0]["title"]
                            image["group"] = reading_group(image)
                        return templates.TemplateResponse(
                            request=request,
                            name="image_rule_preview.html",
                            context={
                                "proposed": proposed,
                                "affected": affected,
                                "unknown": unknown,
                                "before": current["rules"],
                                "description": form["description"][0],
                                "check_count": len(active),
                                "payload": payload,
                                "signature": image_rules.signature(
                                    rule_secret, payload
                                ),
                                "labels": image_rules.LABELS,
                            },
                        )
                    payload = form["payload"][0]
                    if not hmac.compare_digest(
                        form["signature"][0],
                        image_rules.signature(rule_secret, payload),
                    ):
                        raise ValueError("預覽已失效，請重新整理規則")
                    proposed = json.loads(payload)
                    c.execute(sa.select(image_rules.versions).with_for_update()).all()
                    if image_rules.current(c)["id"] != proposed["base"]:
                        raise ValueError("規則已更新，請重新預覽")
                    c.execute(
                        image_rules.versions.insert().values(rules=proposed["rules"])
                    )
                if command == "group":
                    sha = form["sha"][0]
                    group = form["group"][0]
                    if sha not in active or group not in {
                        "text",
                        "appearance",
                        "unused",
                    }:
                        raise ValueError("圖片或分組無效")
                    draft = (
                        c.execute(
                            sa.select(images)
                            .where(images.c.sha256 == sha)
                            .with_for_update()
                        )
                        .mappings()
                        .one()
                    )
                    classification = image_rules.manual_change(
                        draft["classification"],
                        group,
                        form.get("title", [""])[0],
                        confirm_group=form.get("confirm_group", ["false"])[0] == "true",
                    )
                    changed_operation = len(classification.get("history", [])) > len(
                        (draft["classification"] or {}).get("history", [])
                    )
                    data = classification["data"]
                    c.execute(
                        images.update()
                        .where(images.c.sha256 == sha)
                        .values(classification=classification, selected=group == "text")
                    )
                if command in {"exception", "undo_group", "undo_conflict"}:
                    sha = form["sha"][0]
                    if sha not in active:
                        raise ValueError("圖片已不在目前活動中")
                    classification = c.scalar(
                        sa.select(images.c.classification)
                        .where(images.c.sha256 == sha)
                        .with_for_update()
                    )
                    if command in {"undo_group", "undo_conflict"}:
                        classification = image_rules.undo(
                            classification, group_only=command == "undo_conflict"
                        )
                    else:
                        classification = dict(classification or {})
                        classification.update(exception=True, conflict_open=False)
                    c.execute(
                        images.update()
                        .where(images.c.sha256 == sha)
                        .values(
                            classification=classification,
                            selected=classification["data"]["group"] == "text",
                        )
                    )
                    data = classification["data"]
                    group = data["group"]
                if command in {"select", "read"}:
                    readable = {
                        row["sha256"]
                        for row in c.execute(sa.select(images)).mappings()
                        if row["sha256"] in active and reading_group(row) == "text"
                    }
                    selected = set(form.get("selected", [])) & readable
                    for sha in active:
                        c.execute(
                            images.update()
                            .where(images.c.sha256 == sha)
                            .values(selected=sha in selected)
                        )
                if command == "review":
                    for sha in form.get("confirm", []):
                        if sha not in active:
                            raise ValueError("圖片已不在目前活動中，請重新整理")
                        draft = (
                            c.execute(sa.select(images).where(images.c.sha256 == sha))
                            .mappings()
                            .one()
                        )
                        review = latest(c).get(sha)
                        base = (review or {}).get("content") or (
                            draft["claude"] or draft["codex"]
                        )["data"]
                        content = submitted_content(base, form, sha)
                        append(c, sha, content)
                if command in {"unused", "restore"}:
                    sha = form["sha"][0]
                    if sha not in active:
                        raise ValueError("圖片已不在目前活動中")
                    if command == "unused":
                        append(c, sha, unused=True)
                    else:
                        old = (
                            c.execute(
                                sa.select(versions).where(
                                    versions.c.id == int(form["version"][0]),
                                    versions.c.sha256 == sha,
                                )
                            )
                            .mappings()
                            .one()
                        )
                        append(c, sha, old["content"], unused=old["unused"])
            if command in {"classify", "reclassify", "read"}:
                targets = (
                    list(scope)
                    if command in {"classify", "reclassify"}
                    else [u for u in scope if mapping.get(u) in selected]
                )
                job = worker.create(targets, command)
                worker.start(job)
            elif command in {"stop", "resume"}:
                job = form["id"][0]
                getattr(worker, command)(job)
                if command == "resume":
                    worker.start(job)
            elif command not in {
                "select",
                "group",
                "review",
                "unused",
                "restore",
                "exception",
                "undo_group",
                "undo_conflict",
                "rule_preview",
                "rule_confirm",
            }:
                raise ValueError("不支援的操作")
        except (ValueError, KeyError, CliFailure, OSError) as error:
            if command in {"rule_preview", "rule_confirm"}:
                description = form.get("description", [""])[0]
                if command == "rule_confirm":
                    try:
                        description = json.loads(form.get("payload", ["{}"])[0]).get(
                            "description", ""
                        )
                    except ValueError:
                        pass
                request.state.rule_error = (
                    "規則整理或套用失敗，請重新預覽；目前規則未變更。"
                )
                request.state.rule_description = description
                with worker.engine.connect() as c:
                    response = home(request, c)
                response.status_code = 400
                return response
            raise HTTPException(400, str(error)) from None
        if command in {
            "group",
            "undo_group",
            "undo_conflict",
            "exception",
        } and "application/json" in request.headers.get("accept", ""):
            return JSONResponse(
                {
                    "sha": sha,
                    "group": group,
                    "title": data.get("title") or "",
                    "conflict": image_rules.conflict(classification),
                    "pending": classification.get("pending", False),
                    "auto_title": classification.get("auto_title", False),
                    "undoable": command == "group" and changed_operation,
                }
            )
        return RedirectResponse("/image-text", status_code=303)
