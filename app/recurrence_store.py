"""Read current official rules and independently versioned maintainer anchors."""

import re
from contextvars import ContextVar
from copy import deepcopy
from datetime import datetime, timedelta

import sqlalchemy as sa

from app import models as m
from app.recurrence import occurrences, recurrence_rule


def windows(period, start, end):
    value = period.get("recurrence")
    if not value:
        return []
    anchor = value["anchor"]
    lower = datetime.fromisoformat(anchor["not_before"])
    return [
        (a, b) for a, b in occurrences(value["rule"], anchor, start, end) if a >= lower
    ]


def project(values, rules):
    result = deepcopy(values)
    for (aid, _mid), value in result.items():
        if aid not in rules:
            continue
        rule, anchor = rules[aid]
        period = {
            "source": rule["source"]
            if rule
            else value.get("participation", {}).get("source")
        }
        try:
            lower = datetime.fromisoformat(anchor["not_before"])
            valid = lower.tzinfo is not None and occurrences(
                rule, anchor, lower, lower + timedelta(days=28)
            )
        except (TypeError, KeyError, ValueError):
            valid = False
        if valid:
            period.update(
                permanent=True, recurrence={"rule": rule, "anchor": deepcopy(anchor)}
            )
        else:
            period["recurrence_pending"] = True
        value["participation"] = period
    return result


request_anchors = ContextVar("request_anchors", default=None)


def anchor_table_name(connection):
    schema = (
        connection.get_execution_options().get("schema_translate_map", {}).get(None)
    )
    return (
        connection.dialect.identifier_preparer.quote_schema(schema) + "."
        if schema
        else ""
    ) + "recurrence_anchors"


def evidence_query(query, connection):
    """Return needed evidence once per version, within the existing SELECT."""
    # Rank only the requested periods, including single-method detail reads.
    periods = query.add_columns(
        sa.func.row_number()
        .over(
            partition_by=m.periods.c.activity_version_id,
            order_by=m.periods.c.id,
        )
        .label("evidence_row")
    ).subquery("timeline_rows")
    blocks = m.activity_blocks.join(
        m.original_blocks, m.original_blocks.c.id == m.activity_blocks.c.block_id
    )
    # Keep full source context for legacy delivery projection as well as rules.
    relevant_versions = (
        sa.select(m.activity_blocks.c.activity_version_id)
        .select_from(blocks)
        .where(
            m.activity_blocks.c.activity_version_id.in_(
                query.with_only_columns(m.periods.c.activity_version_id)
            ),
        )
        .group_by(m.activity_blocks.c.activity_version_id)
        .having(
            sa.func.bool_or(m.original_blocks.c.text.contains("週為週期進行"))
            | (
                sa.func.bool_or(m.original_blocks.c.text.contains("1900/"))
                & sa.func.bool_or(m.original_blocks.c.text.contains("將於"))
            )
        )
    )
    evidence = (
        sa.select(
            m.activity_blocks.c.activity_version_id,
            sa.func.jsonb_agg(
                sa.func.jsonb_build_object(
                    "id",
                    m.original_blocks.c.source_id,
                    "text",
                    m.original_blocks.c.text,
                )
            ).label("recurrence_sources"),
        )
        .select_from(blocks)
        .where(m.activity_blocks.c.activity_version_id.in_(relevant_versions))
        .group_by(m.activity_blocks.c.activity_version_id)
        .subquery("version_evidence")
    )
    return sa.select(
        *[c for c in periods.c if c.key != "evidence_row"],
        evidence.c.recurrence_sources,
        sa.func.to_regclass(anchor_table_name(connection))
        .is_not(None)
        .label("anchors_available"),
        sa.func.to_regclass(
            anchor_table_name(connection).removesuffix("recurrence_anchors")
            + "routine_matches"
        )
        .is_not(None)
        .label("routine_available"),
    ).select_from(
        periods.outerjoin(
            evidence,
            (periods.c.activity_version_id == evidence.c.activity_version_id)
            & (periods.c.evidence_row == 1),
        )
    )


def load(connection, values, *, rows=None, official_only=False):
    ids = {aid for aid, _ in values}
    if not ids:
        return values
    if rows is not None:
        available = bool(rows and rows[0]["anchors_available"])
    else:
        available = (
            connection.scalar(
                sa.select(sa.func.to_regclass(anchor_table_name(connection)))
            )
            is not None
        )
    from app import routine_store

    anchors = {}
    times = {}
    if available:
        cache = request_anchors.get()
        key = (connection, anchor_table_name(connection))
        if cache is None or key not in cache:
            table = m.recurrence_anchors
            query = sa.select(table.c.activity_id, table.c.anchor).order_by(
                table.c.version
            )
            if (
                rows[0]["routine_available"]
                if rows
                else routine_store.available(connection)
            ):
                latest = routine_store.batch_evidence().subquery()
                query = (
                    sa.select(
                        sa.func.coalesce(
                            table.c.activity_id, latest.c.activity_id
                        ).label("activity_id"),
                        table.c.anchor,
                        latest.c.evidence,
                        latest.c.decision,
                    )
                    .select_from(
                        table.join(
                            latest,
                            table.c.activity_id == latest.c.activity_id,
                            full=True,
                        )
                    )
                    .order_by(table.c.version)
                )
            for row in connection.execute(query):
                if row.anchor is not None:
                    anchors[row.activity_id] = row.anchor
                if getattr(row, "evidence", None) is not None:
                    times[row.activity_id] = row
            if cache is not None:
                cache[key] = (anchors, times)
        else:
            anchors, times = cache[key]
    current = (
        m.activities.join(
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
        .join(
            m.activity_blocks,
            m.activity_blocks.c.activity_version_id == m.activity_versions.c.id,
        )
        .join(m.original_blocks, m.original_blocks.c.id == m.activity_blocks.c.block_id)
    )
    rules = {}
    sources = {}
    evidence_rows = (
        [
            {"id": aid, "source_id": source["id"], "text": source["text"]}
            for aid, evidence in {
                row["activity_id"]: row["recurrence_sources"]
                for row in rows
                if row["recurrence_sources"]
            }.items()
            for source in evidence
        ]
        if rows is not None
        else connection.execute(
            sa.select(
                m.activities.c.id,
                m.original_blocks.c.source_id,
                m.original_blocks.c.text,
            )
            .select_from(current)
            .where(m.activities.c.id.in_(ids))
        ).mappings()
    )
    for row in evidence_rows:
        source = {"id": row["source_id"], "text": row["text"]}
        sources.setdefault(row["id"], []).append(source)
        rule = recurrence_rule(source)
        if rule:
            rules.setdefault(row["id"], []).append(rule)
    selected = {}
    for aid in ids:
        candidates = rules.get(aid, [])
        unique = {
            tuple((k, str(v)) for k, v in r.items() if k != "source")
            for r in candidates
        }
        if candidates or aid in anchors:
            selected[aid] = (
                candidates[0] if len(unique) == 1 else None,
                anchors.get(aid),
            )
    result = project(values, selected)
    from app.periods import DELIVERY, timeline

    for aid, evidence in sources.items():
        placeholder = next(
            (s for s in evidence if re.search(r"1900/.*2100/", s["text"])), None
        )
        if not placeholder or not any(DELIVERY.search(s["text"]) for s in evidence):
            continue
        parsed = timeline(
            {"sources": evidence, "date": placeholder, "period_rule": "v2"}
        )["participation"]
        if not parsed.get("deadline_only"):
            continue
        for (target, _mid), value in result.items():
            old = value.get("participation", {})
            if target == aid and (
                old.get("permanent")
                or not (old.get("start") or old.get("end") or old.get("phases"))
            ):
                value["participation"] = deepcopy(parsed)
    if official_only or not times:
        return result
    return routine_store.project(result, times)


def inference_note(anchor):
    return (
        "每兩週舉辦一次，依 "
        + datetime.fromisoformat(anchor["not_before"]).strftime("%Y/%m/%d")
        + " 首次舉辦日推算"
    )


def phase_windows(anchor, start, end):
    """Ignore optional phases as a group if any entry is invalid."""
    phases = anchor.get("phases", [])
    if not isinstance(phases, list):
        return []
    result = []
    for phase in phases:
        if not isinstance(phase, dict):
            return []
        a, b = phase.get("start_minutes"), phase.get("end_minutes")
        name = phase.get("name")
        if (
            not isinstance(name, str)
            or not name.strip()
            or type(a) is not int
            or type(b) is not int
            or not 0 <= a < b <= (end - start).total_seconds() / 60
        ):
            return []
        result.append(
            (name, start + timedelta(minutes=a), start + timedelta(minutes=b))
        )
    return result


def label(period, now):
    value = period["recurrence"]
    candidates = windows(period, now - timedelta(days=28), now + timedelta(days=28))
    past = [(a, b) for a, b in candidates if a <= now]
    future = [(a, b) for a, b in candidates if a > now]

    def text(pair):
        return " ～ ".join(p.strftime("%Y/%m/%d %H:%M") for p in pair)

    return "常駐活動；" + "；".join(
        [
            *(["最近一次 " + text(past[-1])] if past else []),
            *(["下次 " + text(future[0])] if future else []),
            *(
                [
                    name + " " + text((a, b))
                    for name, a, b in phase_windows(value["anchor"], *future[0])
                ]
                if future
                else []
            ),
            inference_note(value["anchor"]),
        ]
    )


def save(connection, aid, anchor, *, now):
    from app.notice_jobs import write_lock

    write_lock(connection)
    if connection.engine.url.database not in {"maple_test", "maple_py"}:
        raise ValueError("Unsupported database")
    values = load(connection, {(aid, None): {}})
    rule = values[(aid, None)].get("participation", {}).get("source")
    parsed = recurrence_rule(rule or {})
    projected = project({(aid, None): {}}, {aid: (parsed, anchor)})
    if not projected[(aid, None)]["participation"].get("recurrence"):
        raise ValueError(
            "Anchor must match current official rule and include an aware lower bound"
        )
    version = (
        connection.scalar(
            sa.select(sa.func.max(m.recurrence_anchors.c.version)).where(
                m.recurrence_anchors.c.activity_id == aid
            )
        )
        or 0
    ) + 1
    connection.execute(
        m.recurrence_anchors.insert().values(
            activity_id=aid, version=version, anchor=deepcopy(anchor), created_at=now
        )
    )
    if request_anchors.get() is not None:
        request_anchors.get().clear()
    return version
