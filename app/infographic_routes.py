"""Editor and SVG preview using the activity note's existing presentation."""

from io import BytesIO
from typing import Annotated
from urllib.parse import quote
from zipfile import ZipFile

from fastapi import Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from resvg_py import svg_to_bytes
from sqlalchemy import text
from sqlalchemy.engine import Connection

from app.infographic import (
    FIELD_LIMITS,
    empty_values,
    project_infographic,
    save_version,
    version_history,
)
from app.infographic_svg import FONT_PATH, render_infographic
from app.notes import activity_note
from app.writes import correction_form, require_write


def install_infographics(app, templates, clock, connection_dependency):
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

    def page(request, note, history, values=None, error=None):
        if values is None:
            values = history[0] if history else empty_values()
        data = project_infographic(note, values)
        return templates.TemplateResponse(
            request=request,
            name="infographic.html",
            status_code=400 if error else 200,
            context={
                "note": note,
                "values": values,
                "data": data,
                "history": history,
                "svg": render_infographic(data).svg(),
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
        return page(request, note, version_history(connection, activity_id))

    @app.get("/activities/{activity_id}/infographic/download/{format}")
    def download(
        activity_id: str,
        format: str,
        connection: Annotated[Connection | None, Depends(connection_dependency)],
    ):
        if format not in {"svg", "png", "zip"}:
            raise HTTPException(404, "找不到這個下載格式")
        note = note_for(connection, activity_id)
        history = version_history(connection, activity_id)
        document = render_infographic(
            project_infographic(note, history[0] if history else empty_values())
        )

        def png(card=None):
            return svg_to_bytes(
                svg_string=document.svg(card),
                skip_system_fonts=True,
                font_files=[str(FONT_PATH)],
            )

        if format == "svg":
            content, media = document.svg().encode("utf-8"), "image/svg+xml"
        elif format == "png":
            content, media = png(), "image/png"
        else:
            buffer = BytesIO()
            with ZipFile(buffer, "w") as archive:
                archive.writestr("0-full.png", png())
                for index, card in enumerate(document.cards, 1):
                    archive.writestr(f"{index}-{card.key}.png", png(card.key))
            content, media = buffer.getvalue(), "application/zip"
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
        connection.execute(text("SELECT pg_advisory_xact_lock(160012)"))
        note = note_for(connection, activity_id)
        history = version_history(connection, activity_id)
        try:
            save_version(connection, note, form, history)
        except HTTPException as error:
            if error.status_code != 400:
                raise
            values = {k: form.get(k, [""])[0] for k in FIELD_LIMITS}
            values["selected_rewards"] = form.get("selected_rewards", [])
            values["selected_methods"] = form.get("selected_methods", [])
            return page(request, note, history, values, error.detail)
        connection.commit()
        return RedirectResponse(
            f"/activities/{activity_id}/infographic", status_code=303
        )
