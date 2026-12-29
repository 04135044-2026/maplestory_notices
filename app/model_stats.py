"""Private attempt statistics with five SELECTs independent of record count."""

from datetime import datetime, time, timedelta
from typing import Annotated

import sqlalchemy as sa
from fastapi import Depends, HTTPException, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.engine import Connection

from app import models as m
from app.admin_failures import model_failures
from app.model_call_import import available
from app.periods import TAIPEI
from app.writes import require_private_page

PERIODS = {"7": "最近 7 天", "30": "最近 30 天", "90": "最近 90 天", "all": "全部"}


def model_statistics(connection, now, period="30"):
    if period not in PERIODS:
        raise HTTPException(422, "請選擇最近 7 天、30 天、90 天或全部。")
    result = {"period": period, "periods": PERIODS, "available": False}
    if connection is None or not available(connection):
        return result
    calls = m.model_calls
    conditions = []
    if period != "all":
        today = now.astimezone(TAIPEI).date()
        start = datetime.combine(
            today - timedelta(days=int(period) - 1), time(), TAIPEI
        )
        end = datetime.combine(today + timedelta(days=1), time(), TAIPEI)
        conditions = [calls.c.occurred_at >= start, calls.c.occurred_at < end]
    totals = dict(
        connection.execute(
            sa.select(
                sa.func.count().label("count"),
                sa.func.count().filter(calls.c.success).label("success"),
                sa.func.sum(calls.c.total_tokens).label("tokens"),
                sa.func.count(calls.c.total_tokens).label("token_known"),
                sa.func.avg(calls.c.duration_ms).label("duration_ms"),
            ).where(*conditions)
        )
        .mappings()
        .one()
    )
    model = sa.func.coalesce(calls.c.actual_model, calls.c.configured_model)
    groups = (
        connection.execute(
            sa.select(
                model.label("model"),
                calls.c.provider,
                calls.c.purpose,
                calls.c.key_source,
                sa.func.count().label("count"),
                sa.func.count().filter(calls.c.success).label("success"),
                sa.func.avg(calls.c.duration_ms).label("duration_ms"),
                sa.func.sum(calls.c.total_tokens).label("tokens"),
            )
            .where(*conditions)
            .group_by(model, calls.c.provider, calls.c.purpose, calls.c.key_source)
            .order_by(model, calls.c.provider, calls.c.purpose, calls.c.key_source)
        )
        .mappings()
        .all()
    )
    latest = (
        sa.select(
            calls.c.success,
            sa.func.row_number()
            .over(
                partition_by=[calls.c.run_id, calls.c.target_key],
                order_by=calls.c.attempt_number.desc(),
            )
            .label("position"),
        )
        .where(*conditions, calls.c.method_id.is_not(None))
        .subquery()
    )
    final_success = connection.scalar(
        sa.select(sa.func.count())
        .select_from(latest)
        .where(latest.c.position == 1, latest.c.success)
    )
    failures = (
        connection.execute(
            sa.select(
                calls,
                m.methods.c.activity_id.label("activity_id"),
                m.methods.c.title.label("method_name"),
            )
            .select_from(
                calls.outerjoin(m.methods, calls.c.method_id == m.methods.c.id)
            )
            .where(*conditions, ~calls.c.success)
            .order_by(
                calls.c.occurred_at.desc(),
                calls.c.run_id,
                calls.c.target_key,
                calls.c.attempt_number.desc(),
            )
            .limit(20)
        )
        .mappings()
        .all()
    )
    return {
        **result,
        "available": True,
        "totals": totals,
        "groups": groups,
        "final_success": final_success,
        "failures": failures,
        "failure_groups": model_failures(failures),
    }


def install_model_stats(app, templates, clock, connection_dependency):
    templates.env.filters["stat_number"] = lambda value: (
        "未提供" if value is None else f"{int(value):,}"
    )
    templates.env.filters["stat_seconds"] = lambda value: (
        "未提供" if value is None else f"{value / 1000:,.1f} 秒"
    )

    @app.get(
        "/stats/models",
        response_class=HTMLResponse,
        dependencies=[Depends(require_private_page)],
    )
    def model_stats_page(
        request: Request,
        connection: Annotated[Connection | None, Depends(connection_dependency)],
    ):
        view = model_statistics(
            connection, clock(), request.query_params.get("period", "30")
        )
        return templates.TemplateResponse(
            request=request, name="model_stats.html", context=view
        )
