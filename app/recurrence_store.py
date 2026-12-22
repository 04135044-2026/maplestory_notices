"""Read current official rules and independently versioned maintainer anchors."""

import re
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


def load(connection, values):
    ids = {aid for aid, _ in values}
    if not ids:
        return values
    anchors = {}
    for row in connection.execute(
        sa.select(m.recurrence_anchors)
        .where(m.recurrence_anchors.c.activity_id.in_(ids))
        .order_by(m.recurrence_anchors.c.version)
    ).mappings():
        anchors[row["activity_id"]] = row["anchor"]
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
    for row in connection.execute(
        sa.select(
            m.activities.c.id, m.original_blocks.c.source_id, m.original_blocks.c.text
        )
        .select_from(current)
        .where(m.activities.c.id.in_(ids))
    ).mappings():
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
            "基準來源：" + value["anchor"]["source_note"],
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
    return version
