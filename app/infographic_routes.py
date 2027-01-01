"""Editor and SVG preview using the activity note's existing presentation."""

import json
from contextlib import contextmanager
from dataclasses import asdict
from datetime import date, datetime
from typing import Annotated
from urllib.parse import quote

from fastapi import Depends, HTTPException, Request
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
    Response,
)
from pydantic import ValidationError
from sqlalchemy import delete, inspect, select, text
from sqlalchemy.engine import Connection

from app import infographic_shorten as ai
from app import models as m
from app.image_cli import CliFailure
from app.infographic import (
    FIELD_LIMITS,
    draft_version,
    empty_values,
    project_infographic,
    save_version,
    version_history,
)
from app.infographic_content import dated_states
from app.infographic_documents import Crop, Settings, current_layout, draw, save_palette
from app.infographic_images import (
    UPLOAD_LIMIT,
    image_content,
    official_urls,
    store_image,
    store_official,
)
from app.infographic_palettes import THEME_NAMES, Colors, suggestions
from app.infographic_svg import FONT_PATH, OVERFLOW, THEMES
from app.notes import activity_note
from app.periods import TAIPEI
from app.writes import correction_form, require_write


def install_infographics(app, templates, clock, connection_dependency):
    def ready(connection):
        if connection is None:
            raise HTTPException(503, "尚未設定活動資料庫")
        schema = (
            connection.get_execution_options().get("schema_translate_map", {}).get(None)
        )
        return inspect(connection).has_table("infographic_images", schema=schema)

    def require_storage(connection):
        if not ready(connection):
            raise HTTPException(503, "懶人包需先更新資料庫至 0033")

    def note_for(connection, activity_id):
        if connection is None:
            raise HTTPException(503, "尚未設定活動資料庫")
        try:
            note = activity_note(
                connection,
                activity_id,
                now=clock(),
                for_display=True,
                for_infographic=True,
            )
        except ValueError:
            raise HTTPException(503, "活動資料尚未準備好") from None
        if note is None:
            raise HTTPException(404, "找不到這個活動")
        return note

    def page(connection, request, note, history, values=None, error=None):
        if values is None:
            values = history[0] if history else empty_values()
        instant = clock()
        data = project_infographic(note, values, now=instant)
        defaults = current_layout(connection)
        doc = values.get("document") or {}
        settings = dict(doc.get("settings", defaults))
        settings.setdefault("opacity", 1)
        if not settings.get("theme"):
            settings["theme"] = data["theme"]
        if error:
            settings.update(values.get("draft", {}))
        original = (
            project_infographic(note, empty_values(), now=instant)
            if history or error or values.get("document")
            else data
        )
        if not settings.get("explicit_rewards") and not values.get("selected_rewards"):
            values = {**values, "selected_rewards": [r["key"] for r in data["rewards"]]}
        layout = draw(connection, data, values)
        source = {
            k: original[k]
            for k in (
                "title",
                "date",
                "requirements",
                "steps",
                "limits",
                "days",
                "common",
            )
        }
        source["days"] = [dict(day) for day in original["days"]]
        for day in source["days"]:
            day["date"] = day["date"].isoformat()
        active = {k: data[k] for k in source if k != "days"}
        choices = original["choices"]

        palettes = (
            {}
            if request.app.state.read_only
            else dict(
                connection.execute(
                    select(
                        m.infographic_palettes.c.name, m.infographic_palettes.c.colors
                    ).order_by(m.infographic_palettes.c.name)
                ).all()
            )
        )
        editor_state = dict(
            models={} if request.app.state.read_only else ai.models(),
            palettes=palettes,
            frozen=doc.get("snapshot", {}).get("palette"),
            settings=settings,
            defaults=defaults,
            choices=choices,
            limit_choices=original["limit_choices"],
            source=source,
            current=active,
            marks=data["marks"],
            limits={"advice": ["提醒", FIELD_LIMITS["advice"][1]]},
            rows=data["rewards"],
            numbers={k: values.get(k, "") for k in FIELD_LIMITS},
            images=[]
            if request.app.state.read_only
            else official_urls(connection, note["id"]),
            selected=values["selected_rewards"],
            day=instant.astimezone(TAIPEI).date().isoformat(),
            overflow=OVERFLOW in layout.issues(),
        )
        return templates.TemplateResponse(
            request=request,
            name="infographic.html",
            status_code=400 if error else 200,
            context={
                "warning": OVERFLOW,
                "note": note,
                "values": values,
                "data": data,
                "history": history,
                "svg": layout.svg(embed=False),
                "editor": editor_state,
                "themes": THEMES,
                "theme_names": THEME_NAMES,
                "base": str(history[0]["id"]) if history else "",
                "error": error,
            },
        )

    @app.post(
        "/activities/{activity_id}/infographic/shorten",
        dependencies=[Depends(require_write)],
    )
    def shorten(
        activity_id: str,
        request: Request,
        form: Annotated[dict, Depends(correction_form)],
    ):
        if not ai.busy.acquire(blocking=False):
            raise HTTPException(409, "已有改短請求處理中，請等完成後再試。")
        try:
            try:
                provider = form["provider"][0]
                model = form["model"][0]
                draft = Settings.model_validate_json(form["settings"][0])
                selected = form.get("selected_rewards", [])
                if len(set(selected)) > 5:
                    raise ValueError
            except (KeyError, ValueError):
                raise HTTPException(400, "請檢查文字與勾選的獎勵。") from None
            # Release the connection before starting either CLI.
            with contextmanager(connection_dependency)(request) as connection:
                require_storage(connection)
                note = note_for(connection, activity_id)
                official, rewards = ai.material(note, draft, selected)
            fields = draft.model_dump(
                include={
                    "title",
                    "date",
                    "requirements",
                    "steps",
                    "limits",
                    "extra",
                    "common",
                    "offers",
                    "level",
                }
            )
            fields["advice"] = form.get("advice", [""])[0]
            fields["methods"] = form.get("selected_methods", [])
            result = ai.shorten(provider, model, official, fields, rewards)
            result["numbers"] = sorted(ai.numbers("\n".join(official)))
            return result
        except CliFailure as error:
            raise HTTPException(502, ai.MESSAGES[error.category]) from None
        finally:
            ai.busy.release()

    @app.get("/infographic-font.ttf")
    def preview_font():
        return FileResponse(
            FONT_PATH,
            media_type="font/ttf",
            headers={"Cache-Control": "private, max-age=86400"},
        )

    @app.get("/activities/{activity_id}/infographic", response_class=HTMLResponse)
    def editor(
        request: Request,
        activity_id: str,
        connection: Annotated[Connection | None, Depends(connection_dependency)],
    ):
        note = note_for(connection, activity_id)
        if not ready(connection):
            return templates.TemplateResponse(
                request=request,
                name="infographic.html",
                context={"note": note, "pending": True},
            )
        return page(connection, request, note, version_history(connection, activity_id))

    @app.get("/activities/{activity_id}/infographic/download/{format}")
    def download(
        activity_id: str,
        format: str,
        connection: Annotated[Connection | None, Depends(connection_dependency)],
    ):
        if format not in {"svg", "png", "zip"}:
            raise HTTPException(404, "找不到這個下載格式")
        require_storage(connection)
        note = note_for(connection, activity_id)
        history = version_history(connection, activity_id)
        values = history[0] if history else empty_values()
        document = draw(
            connection, project_infographic(note, values, now=clock()), values
        )

        if format == "svg":
            content, media = document.svg().encode("utf-8"), "image/svg+xml"
        elif format == "png":
            content, media = document.png(), "image/png"
        else:
            content, media = document.archive(), "application/zip"
        return Response(
            content,
            media_type=media,
            headers={
                "Content-Disposition": (
                    "attachment; "
                    f'filename="infographic-{quote(activity_id, safe="")}.{format}"; '
                    f"filename*=UTF-8''{quote(note['title'], safe='')}.{format}"
                )
            },
        )

    @app.post(
        "/activities/{activity_id}/infographic/preview",
        dependencies=[Depends(require_write)],
    )
    def preview(
        activity_id: str,
        form: Annotated[dict, Depends(correction_form)],
        connection: Annotated[Connection | None, Depends(connection_dependency)],
    ):
        require_storage(connection)
        note = note_for(connection, activity_id)
        history = version_history(connection, activity_id, latest_only=True)
        instant = clock()
        values = draft_version(
            connection, note, {**form, "action": ["save"]}, history, now=instant
        )
        data = project_infographic(note, values, now=instant)
        # The tab retains its Taipei day even if the draft spans midnight.
        if "preview_day" in form:
            try:
                opened = date.fromisoformat(form["preview_day"][0])
            except ValueError:
                raise HTTPException(400, "請重新載入頁面以更新日期") from None
            dated_states(
                data["days"], datetime.combine(opened, datetime.min.time(), TAIPEI)
            )
        layout = draw(connection, data, values)
        return {
            "svg": layout.svg(embed=False),
            "marks": data["marks"],
            "overflow": OVERFLOW in layout.issues(),
            "labels": {row["key"]: row["label"] for row in data["rewards"]},
        }

    @app.get("/activities/{activity_id}/infographic/image/{digest}")
    def artwork(
        activity_id: str,
        digest: str,
        request: Request,
        connection: Annotated[Connection | None, Depends(connection_dependency)],
    ):
        require_storage(connection)
        if request.app.state.read_only:
            raise HTTPException(403, "唯讀模式")
        from sqlalchemy import select

        from app import models as m

        images = m.infographic_images
        row = connection.execute(
            select(images.c.content, images.c.mime).where(images.c.digest == digest)
        ).first()
        if not row:
            raise HTTPException(404, "找不到這張圖片，請重新選擇")
        return Response(
            bytes(row.content),
            media_type=row.mime,
            headers={"Cache-Control": "private, max-age=86400"},
        )

    @app.post(
        "/activities/{activity_id}/infographic", dependencies=[Depends(require_write)]
    )
    def write(
        request: Request,
        activity_id: str,
        form: Annotated[dict, Depends(correction_form)],
        connection: Annotated[Connection | None, Depends(connection_dependency)],
    ):
        if connection is None:
            raise HTTPException(503, "尚未設定活動資料庫")
        require_storage(connection)
        connection.execute(text("SELECT pg_advisory_xact_lock(160012)"))
        note = note_for(connection, activity_id)
        history = version_history(connection, activity_id)
        wants_json = request.headers.get("accept") == "application/json"
        try:
            version = save_version(connection, note, form, history, now=clock())
        except HTTPException as error:
            if error.status_code != 400 or wants_json:
                raise
            values = {k: form.get(k, [""])[0] for k in FIELD_LIMITS}
            values["selected_rewards"] = form.get("selected_rewards", [])
            values["selected_methods"] = form.get("selected_methods", [])
            try:
                draft = json.loads(form.get("settings", ["{}"])[0])
                if isinstance(draft, dict):
                    values["draft"] = draft
            except ValueError:
                pass
            return page(connection, request, note, history, values, error.detail)
        connection.commit()
        if wants_json:
            if version is None:
                version = history[0]["id"]
                message = f"內容沒有變更，仍是第 {len(history)} 版。"
            elif form["action"] == ["restore"]:
                restored = next(
                    i
                    for i, row in enumerate(reversed(history), 1)
                    if str(row["id"]) == form["version_id"][0]
                )
                message = f"已還原第 {restored} 版，儲存為第 {len(history) + 1} 版。"
            else:
                message = f"已儲存第 {len(history) + 1} 版。"
            return JSONResponse({"version": str(version), "message": message})
        return RedirectResponse(
            f"/activities/{activity_id}/infographic", status_code=303
        )

    async def upload_body(request: Request):
        content = bytearray()
        async for chunk in request.stream():
            if len(content) + len(chunk) > UPLOAD_LIMIT:
                raise HTTPException(413, "圖片超過 10 MB")
            content.extend(chunk)
        return bytes(content)

    @app.post(
        "/activities/{activity_id}/infographic/upload",
        dependencies=[Depends(require_write)],
    )
    def upload(
        activity_id: str,
        content: Annotated[bytes, Depends(upload_body)],
        connection: Annotated[Connection | None, Depends(connection_dependency)],
    ):
        require_storage(connection)
        note_for(connection, activity_id)
        try:
            digest = store_image(connection, content)
        except ValueError as error:
            raise HTTPException(400, str(error)) from None
        connection.commit()
        return {"digest": digest}

    @app.post(
        "/activities/{activity_id}/infographic/official",
        dependencies=[Depends(require_write)],
    )
    def official(
        activity_id: str,
        form: Annotated[dict, Depends(correction_form)],
        connection: Annotated[Connection | None, Depends(connection_dependency)],
    ):
        require_storage(connection)
        note_for(connection, activity_id)
        try:
            digest = store_official(connection, activity_id, form.get("url", [""])[0])
        except ValueError as error:
            raise HTTPException(400, str(error)) from None
        connection.commit()
        return {"digest": digest}

    @app.post(
        "/activities/{activity_id}/infographic/palettes",
        dependencies=[Depends(require_write)],
    )
    def palettes(
        activity_id: str,
        form: Annotated[dict, Depends(correction_form)],
        connection: Annotated[Connection | None, Depends(connection_dependency)],
    ):
        require_storage(connection)
        note_for(connection, activity_id)
        action = form.get("action", [""])[0]
        name = form.get("name", [""])[0].strip()
        table = m.infographic_palettes
        try:
            if action == "suggest":
                crop = Crop.model_validate_json(form.get("top", [""])[0])
                content = image_content(connection, crop.digest)
                return {"suggestions": suggestions(content, crop.model_dump())}
            colors = Colors.model_validate_json(form.get("colors", [""])[0])
            theme = colors.theme()
            if action == "create":
                save_palette(connection, name, theme)
                message = "已新增配色，所有活動都能使用。"
            elif action == "delete":
                removed = connection.scalar(
                    delete(table)
                    .where(table.c.name == name, table.c.colors == asdict(theme))
                    .returning(table.c.name)
                )
                if removed is None:
                    raise ValueError("配色已刪除或變更，請重新載入後再試。")
                message = "已刪除配色，已儲存的版本會保留原色。"
            else:
                raise ValueError("請選擇配色操作")
        except ValidationError:
            raise HTTPException(400, "請檢查圖片範圍或三個六位色碼") from None
        except ValueError as error:
            raise HTTPException(400, str(error)) from None
        connection.commit()
        return {"name": name, "message": message, "palette": asdict(theme)}
