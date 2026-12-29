"""Explicit, local-only image selection and review commands."""

from pathlib import Path
from typing import Annotated

import sqlalchemy as sa
from fastapi import Depends, HTTPException, Request
from fastapi.responses import RedirectResponse, Response

from app.image_cli import CliFailure
from app.image_jobs import ImageWorker, differences, images, jobs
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
from app.images import official_image_url
from app.notes import activity_note
from app.search import search_catalog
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


def inventory(connection, now):
    rows = search_catalog(connection, now=now, for_display=True, include_watches=False)
    ids = dict.fromkeys(r["activity_id"] for r in rows if r["state"] != "已結束")
    result = {}

    def collect(value, aid):
        if isinstance(value, dict):
            if official_image_url(value.get("url")):
                result.setdefault(value["url"], aid)
            for child in value.values():
                collect(child, aid)
        elif isinstance(value, list):
            for child in value:
                collect(child, aid)

    for aid in ids:
        collect(activity_note(connection, aid, now=now, for_display=True), aid)
    return result


def install_images(app, templates, clock, connection_dependency, settings):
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
                    "group": reading_group(draft),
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
        work = list(
            connection.execute(
                sa.select(jobs).order_by(jobs.c.updated_at.desc())
            ).mappings()
        )
        work = [
            j
            for i, j in enumerate(work)
            if i == 0
            or j["status"] != "completed"
            or any(r.get("error") for r in j["results"].values())
        ]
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
            with worker.engine.begin() as c:
                if not available(c):
                    raise HTTPException(503, "圖片文字資料表尚未建立")
                scope = inventory(c, clock())
                mapping = dict(c.execute(sa.select(urls)).all())
                active = {mapping[u] for u in scope if u in mapping}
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
                        c.execute(sa.select(images).where(images.c.sha256 == sha))
                        .mappings()
                        .one()
                    )
                    classification = dict(draft["classification"] or {})
                    data = dict(classification.get("data") or {})
                    data.update(
                        group=group,
                        title=form.get("title", [data.get("title")])[0],
                        useful=group == "text",
                    )
                    classification.update(data=data, manual=True)
                    c.execute(
                        images.update()
                        .where(images.c.sha256 == sha)
                        .values(classification=classification, selected=group == "text")
                    )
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
            elif command not in {"select", "group", "review", "unused", "restore"}:
                raise ValueError("不支援的操作")
        except (ValueError, KeyError, CliFailure) as error:
            raise HTTPException(400, str(error)) from None
        return RedirectResponse("/image-text", status_code=303)
