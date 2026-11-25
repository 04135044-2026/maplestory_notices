"""Private synchronous manual splitting pages and form writes."""

from pathlib import Path
from typing import Annotated

from fastapi import Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from app.images import official_image_url
from app.manual_splits import apply_split, split_view
from app.split_rules import SplitError
from app.writes import correction_form, require_private_page, require_write


def install_splits(
    app, templates, clock, connection_dependency, transactions_dependency
):
    def render(request, connection, nid, *, form=None, error=None, status=200):
        if connection is None:
            raise HTTPException(503, "尚未設定公告資料庫")
        try:
            view = split_view(
                connection,
                nid,
                method=request.query_params.get("method", "") if form is None else "",
                version=request.query_params.get("version", ""),
                form=form,
            )
        except SplitError as cause:
            raise HTTPException(cause.status, str(cause)) from None
        for block in view["document"]["blocks"]:
            block["preview"] = {
                "text": block["text"],
                "structure": block,
                "images": [
                    {"src": url, "caption": "官方公告圖片", "alt": "官方公告圖片"}
                    for url in block.get("images", [])
                    if official_image_url(url)
                ],
            }
        # Keep the display-only projection out of the editor JSON.
        view["editor_data"] = [
            {
                "id": child["id"],
                "parent": a["id"],
                "title": child["title"],
                "own": child["sourceIds"]
                if not view["stale"] or view["viewing_old"]
                else [],
                "shared": child.get("sharedSourceIds", [])
                if not view["stale"] or view["viewing_old"]
                else [],
            }
            for a in view["items"]
            for child in a["methods"]
        ]
        return templates.TemplateResponse(
            request=request,
            name="split.html",
            status_code=status,
            context={**view, "error": error},
        )

    @app.get("/split.js")
    def split_script():
        return Response(
            (Path(__file__).parent / "static/split.js").read_text(encoding="utf-8"),
            media_type="text/javascript",
        )

    @app.get(
        "/discover/{nid}/split",
        response_class=HTMLResponse,
        dependencies=[Depends(require_private_page)],
    )
    def split_page(
        request: Request,
        nid: str,
        connection: Annotated[object, Depends(connection_dependency)],
    ):
        return render(request, connection, nid)

    @app.post("/discover/{nid}/split", dependencies=[Depends(require_write)])
    def split_write(
        request: Request,
        nid: str,
        form: Annotated[dict, Depends(correction_form)],
        transactions: Annotated[object, Depends(transactions_dependency)],
    ):
        with transactions() as connection:
            if "clear" in form.get("action", []):
                return render(
                    request, connection, nid, form={**form, "own": [], "shared": []}
                )
            try:
                apply_split(connection, nid, form, clock())
            except SplitError as cause:
                return render(
                    request,
                    connection,
                    nid,
                    form=form,
                    error=str(cause),
                    status=cause.status,
                )
        return RedirectResponse("/discover/" + nid + "/split", status_code=303)
