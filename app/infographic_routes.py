"""Editor and SVG preview using the activity note's existing presentation."""

from typing import Annotated
from urllib.parse import quote

from fastapi import Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy import inspect, text
from sqlalchemy.engine import Connection

from app.infographic import (
    FIELD_LIMITS,
    empty_values,
    project_infographic,
    save_version,
    version_history,
)
from app.infographic_documents import draw
from app.infographic_images import UPLOAD_LIMIT, store_image, store_official
from app.notes import activity_note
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
        data = project_infographic(note, values, now=clock())
        return templates.TemplateResponse(
            request=request,
            name="infographic.html",
            status_code=400 if error else 200,
            context={
                "note": note,
                "values": values,
                "data": data,
                "history": history,
                "svg": draw(connection, data, values).svg(),
                "error": error,
            },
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
        try:
            save_version(connection, note, form, history, now=clock())
        except HTTPException as error:
            if error.status_code != 400:
                raise
            values = {k: form.get(k, [""])[0] for k in FIELD_LIMITS}
            values["selected_rewards"] = form.get("selected_rewards", [])
            values["selected_methods"] = form.get("selected_methods", [])
            return page(connection, request, note, history, values, error.detail)
        connection.commit()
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
