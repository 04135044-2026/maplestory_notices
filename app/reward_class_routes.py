"""Private classification table, protected edits and background progress pages."""

import re
from pathlib import Path
from typing import Annotated
from urllib.parse import parse_qs

import sqlalchemy as sa
from fastapi import Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.engine import Connection

from app import models as m
from app.cash_slot_store import available as slots_available
from app.cash_slot_store import save_slot
from app.notice_jobs import write_lock
from app.qa_keys import site_key_source
from app.reward_class_page import available, inventory, query_string, view
from app.reward_class_store import save_correction
from app.reward_class_worker import submit
from app.writes import require_private_page, require_write, watch_form


def class_transactions(request: Request):
    engine = request.app.state.database.engine
    if engine is None:
        raise HTTPException(503, "獎勵分類資料庫尚未設定")
    return engine.begin


def install_reward_classes(app, templates, clock, connection_dependency):
    def render(request, connection, params, *, error=None, status=200):
        try:
            context = view(connection, params)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        return templates.TemplateResponse(
            request=request,
            name="reward_classes.html",
            status_code=status,
            context={
                **context,
                "class_error": error,
                "key_ready": site_key_source() is not None,
            },
        )

    @app.get(
        "/rewards/classes",
        response_class=HTMLResponse,
        dependencies=[Depends(require_private_page)],
    )
    def home(
        request: Request,
        connection: Annotated[Connection | None, Depends(connection_dependency)],
    ):
        return render(request, connection, request.query_params)

    @app.post(
        "/rewards/classes/correct",
        dependencies=[Depends(require_private_page), Depends(require_write)],
    )
    def correct(
        request: Request,
        form: Annotated[dict, Depends(watch_form)],
        transactions: Annotated[object, Depends(class_transactions)],
    ):
        try:
            if set(form) - {
                "key",
                "fine",
                "not_item",
                "action",
                "version",
                "query",
            } or any(len(values) != 1 for values in form.values()):
                raise ValueError("表單欄位重複或無效。")
            values = {key: value[0] for key, value in form.items()}
            action = values.get("action", "save")
            if action not in {"save", "clear", "restore"} or values.get(
                "not_item", ""
            ) not in {"", "1"}:
                raise ValueError("請選擇有效的操作。")
            params = {
                key: value[0]
                for key, value in parse_qs(
                    values.get("query", ""), keep_blank_values=True
                ).items()
                if len(value) == 1
            }
            back = query_string(params)
            with transactions() as connection:
                if not available(connection):
                    raise HTTPException(503, "獎勵分類尚未啟用")
                write_lock(connection)
                row = inventory(connection).get(values.get("key"))
                if row is None:
                    raise ValueError("找不到目前使用的獎勵名稱。")
                version = None
                if action == "restore":
                    try:
                        version = int(values.get("version", ""))
                    except ValueError:
                        raise ValueError("請選擇有效的修正版本。") from None
                    if (
                        version < 1
                        or connection.scalar(
                            sa.select(m.reward_class_corrections.c.version).where(
                                m.reward_class_corrections.c.normalized_name
                                == row["key"],
                                m.reward_class_corrections.c.version == version,
                            )
                        )
                        is None
                    ):
                        raise ValueError("找不到這個修正版本。")
                save_correction(
                    connection,
                    row["name"],
                    values.get("fine"),
                    not_item=values.get("not_item") == "1",
                    cleared=action == "clear",
                    restore=version,
                    now=clock(),
                )
        except ValueError as exc:
            with transactions() as connection:
                return render(request, connection, {}, error=str(exc), status=422)
        return RedirectResponse(
            "/rewards/classes" + ("?" + back if back else ""), status_code=303
        )

    @app.post(
        "/rewards/classes/slot",
        dependencies=[Depends(require_private_page), Depends(require_write)],
    )
    def correct_slot(
        request: Request,
        form: Annotated[dict, Depends(watch_form)],
        transactions: Annotated[object, Depends(class_transactions)],
    ):
        try:
            if set(form) - {"key", "slot", "action", "version", "query"} or any(
                len(v) != 1 for v in form.values()
            ):
                raise ValueError("表單欄位重複或無效。")
            values = {k: v[0] for k, v in form.items()}
            action = values.get("action", "save")
            if action not in {"save", "clear", "restore"}:
                raise ValueError("請選擇有效的操作。")
            back = query_string(
                {
                    k: v[0]
                    for k, v in parse_qs(
                        values.get("query", ""), keep_blank_values=True
                    ).items()
                    if len(v) == 1
                }
            )
            version = None
            if action == "restore":
                try:
                    version = int(values.get("version", ""))
                except ValueError:
                    raise ValueError("請選擇有效的部位版本。") from None
            with transactions() as connection:
                if not available(connection) or not slots_available(connection):
                    raise HTTPException(503, "部位標記尚未啟用")
                write_lock(connection)
                row = inventory(connection).get(values.get("key"))
                if row is None or row["fine"] != "點裝" or row["not_item"]:
                    raise ValueError("請選擇目前使用的點裝名稱。")
                save_slot(
                    connection,
                    row["name"],
                    values.get("slot"),
                    cleared=action == "clear",
                    restore=version,
                    now=clock(),
                )
        except ValueError as exc:
            with transactions() as connection:
                return render(request, connection, {}, error=str(exc), status=422)
        return RedirectResponse(
            "/rewards/classes" + ("?" + back if back else ""), status_code=303
        )

    @app.post(
        "/rewards/classes/classify",
        dependencies=[Depends(require_private_page), Depends(require_write)],
    )
    def classify_new(
        request: Request,
        form: Annotated[dict, Depends(watch_form)],
        transactions: Annotated[object, Depends(class_transactions)],
    ):
        if form:
            raise HTTPException(422, "分類表單不得附加其他欄位")
        if site_key_source() is None:
            raise HTTPException(422, "尚未設定網站模型金鑰，無法分類")
        worker = request.app.state.class_worker
        if worker is None:
            raise HTTPException(503, "分類背景服務尚未啟用")
        try:
            with transactions() as connection:
                if not available(connection):
                    raise HTTPException(503, "獎勵分類尚未啟用")
                ident = submit(connection, clock())
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        worker.enqueue()
        return RedirectResponse("/rewards/classes/runs/" + ident, status_code=303)

    def get_job(connection, ident):
        if not re.fullmatch(r"[a-f0-9]{32}", ident) or not available(connection):
            raise HTTPException(404, "找不到這次分類")
        job = (
            connection.execute(
                sa.select(m.reward_class_jobs).where(m.reward_class_jobs.c.id == ident)
            )
            .mappings()
            .first()
        )
        if job is None:
            raise HTTPException(404, "找不到這次分類")
        return dict(
            id=job["id"],
            status=job["status"],
            step=job["step"],
            processed=job["processed"],
            total=len(job["inputs"]),
            error=job["error"],
        )

    @app.get(
        "/rewards/classes/runs/{ident}",
        response_class=HTMLResponse,
        dependencies=[Depends(require_private_page)],
    )
    def run_page(
        request: Request,
        ident: str,
        connection: Annotated[Connection | None, Depends(connection_dependency)],
    ):
        return templates.TemplateResponse(
            request=request,
            name="reward_class_run.html",
            context={"job": get_job(connection, ident)},
            headers={"Cache-Control": "no-store"},
        )

    @app.get(
        "/rewards/classes/runs/{ident}/status",
        dependencies=[Depends(require_private_page)],
    )
    def run_status(
        ident: str,
        connection: Annotated[Connection | None, Depends(connection_dependency)],
        response: Response,
    ):
        response.headers["Cache-Control"] = "no-store"
        return get_job(connection, ident)

    @app.get(
        "/rewards/classes/progress.js", dependencies=[Depends(require_private_page)]
    )
    def progress_script():
        return Response(
            (Path(__file__).parent / "static/reward-class-progress.js").read_text(
                encoding="utf-8"
            ),
            media_type="text/javascript",
        )
