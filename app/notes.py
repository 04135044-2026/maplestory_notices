"""Read a current activity note in a fixed number of SELECTs."""

import logging
from urllib.parse import quote

from sqlalchemy import select

from app import models as m
from app.corrections import (
    FIELDS,
    compare_corrections,
    edit_changed,
    edit_evidence,
    histories,
)
from app.image_review import public_content, public_groups
from app.images import attach_appearances, attach_images
from app.note_display import TABLE_KINDS, heading_ids, ordered_originals, present_note
from app.note_fields import AGENT_LABELS
from app.notice_periods import announcement_period, with_announcement
from app.notice_rules import effective_rule
from app.periods import _restore_timelines, activity_state, expiring_soon, period_text
from app.summary_sources import contexts_from_rows
from app.summary_store import available, current_summaries

logger = logging.getLogger(__name__)

METHOD_LABELS = {
    "eligibility": "參加資格",
    "steps": "步驟",
    "rewards": "獎勵",
    "costs": "成本",
    "probability": "機率",
    "payment": "付費條件",
    "limits": "限制",
}
PERIOD_LABELS = {
    "participation": "參加期間",
    "opening": "開領時間",
    "claim": "領獎期限",
    "effect": "效果到期",
}


def activity_note(
    connection,
    activity_id,
    *,
    now,
    for_display=False,
    for_manage=False,
    for_infographic=False,
    supplement_notice=True,
):
    """Read shared note content, optionally adding display or reward catalog data."""
    current = (
        connection.execute(
            select(
                m.activities,
                m.activity_versions.c.id.label("version_id"),
                m.activity_versions.c.payload,
                m.activity_versions.c.note_context,
                m.activity_versions.c.image_context,
                m.notices.c.url.label("official_url"),
                m.notices.c.title.label("notice_title"),
                effective_rule().label("rule_version"),
                m.notice_registry.c.published_date,
                m.source_snapshots.c.html.label("notice_html"),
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
            .outerjoin(
                m.notice_registry,
                m.activities.c.notice_id == m.notice_registry.c.notice_id,
            )
            .join(
                m.source_snapshots,
                m.activities.c.snapshot_id == m.source_snapshots.c.id,
            )
            .outerjoin(
                m.notice_rule_versions,
                m.notices.c.id == m.notice_rule_versions.c.notice_id,
            )
            .where(m.activities.c.id == activity_id)
        )
        .mappings()
        .one_or_none()
    )
    if current is None:
        return None
    context = current["note_context"]
    if context is None:
        raise ValueError("Activity note context needs reimport")
    if current["image_context"] is None:
        raise ValueError("Activity image context needs reimport")
    vid = current["version_id"]
    methods = {
        r["id"]: r
        for r in connection.execute(
            select(m.methods).where(m.methods.c.activity_id == activity_id)
        ).mappings()
    }
    from app.recurrence_store import evidence_query, load

    period_rows = list(
        connection.execute(
            evidence_query(
                select(m.periods).where(
                    m.periods.c.activity_version_id == vid,
                    m.periods.c.reward_id.is_(None),
                ),
                connection,
            )
        ).mappings()
    )
    periods = _restore_timelines(
        period_rows,
        require_search=True,
    )
    periods = load(connection, periods, rows=period_rows)
    evidence = {}
    for row in connection.execute(
        select(
            m.activity_blocks.c.source_id,
            m.original_blocks.c.source_id.label("original_id"),
            m.original_blocks.c.text,
            m.original_blocks.c.kind,
            m.original_blocks.c.snapshot_id,
            m.original_blocks.c.structure,
        )
        .join(m.original_blocks, m.original_blocks.c.id == m.activity_blocks.c.block_id)
        .where(m.activity_blocks.c.activity_version_id == vid)
    ).mappings():
        evidence[row["source_id"]] = {
            "source_id": row["original_id"],
            "text": row["text"],
            "kind": row["kind"],
            "snapshot_id": row["snapshot_id"],
            "structure": row["structure"],
        }
    is_v2 = current["rule_version"] == "v2" and not activity_id.startswith("agent-")
    if is_v2:
        headings = heading_ids(bytes(current["notice_html"]).decode("utf-8"))
        for source in evidence.values():
            source["heading"] = source["source_id"] in headings
    summary_ready = is_v2 and available(connection)
    facts_query = select(m.facts).where(m.facts.c.activity_version_id == vid)
    if summary_ready:
        facts_query = facts_query.where(
            m.facts.c.run_id.not_in(select(m.method_summaries.c.run_id))
        )
    facts = list(connection.execute(facts_query).mappings())
    corrections = list(
        connection.execute(
            select(m.correction_versions)
            .where(m.correction_versions.c.activity_id == activity_id)
            .order_by(m.correction_versions.c.id)
        ).mappings()
    )
    links = list(
        connection.execute(
            select(m.method_blocks).where(m.method_blocks.c.activity_version_id == vid)
        ).mappings()
    )
    run = connection.execute(
        select(m.processing_runs.c.outcome).where(
            m.processing_runs.c.id == context["agent_run_id"]
        )
    ).scalar_one_or_none()
    image_records = {
        r["url"]: dict(r)
        for r in connection.execute(select(m.image_records)).mappings()
    }
    if for_display:
        for url, group in public_groups(connection).items():
            image_records.setdefault(url, {})["saved_group"] = group
        for url, content in public_content(connection).items():
            image_records.setdefault(url, {})["reviewed_content"] = content

    summaries = {}
    if summary_ready:
        summaries = current_summaries(
            connection,
            contexts_from_rows(
                [{"id": current["notice_id"], "title": current["notice_title"]}],
                [{**current, "id": activity_id}],
                [{**current, "id": vid, "activity_id": activity_id}],
                list(methods.values()),
                links,
                list(evidence.values()),
            ),
            summary_table_available=True,
        )

    def display_periods(scope):
        values = periods[(activity_id, None if scope == "activity" else scope)]
        return [
            {"kind": key, "label": label, "text": period_text(values[key], now=now)}
            for key, label in PERIOD_LABELS.items()
            if (key != "effect" or values[key].get("source"))
            and (
                scope == "activity"
                or context["period_sources"][scope][key]
                != context["period_sources"]["activity"][key]
            )
        ]

    whole = (
        announcement_period(
            bytes(current["notice_html"]).decode("utf-8"), current["published_date"]
        )
        if supplement_notice
        else None
    )

    def status(scope):
        value = with_announcement(periods[(activity_id, scope)], whole)
        state = activity_state(value, now)
        return {"state": state, "expiring_soon": expiring_soon(value, state, now)}

    order = {fid: index for index, fid in enumerate(context["fact_order"])}
    missing = sorted(f["id"] for f in facts if f["id"] not in order)
    if missing:
        logger.warning(
            "Activity %s has facts absent from fact_order: %s", activity_id, missing
        )
    facts.sort(key=lambda f: (order.get(f["id"], len(order)), f["id"]))
    is_agent = activity_id.startswith("agent-")
    sections = []
    management = {"methods": [], "orphans": []}
    history = histories(corrections)
    for mid in current["payload"]["method_ids"]:
        if mid not in methods:
            continue
        summary = summaries.get(mid)
        accepted = (
            summary["facts"] if summary else [f for f in facts if f["method_id"] == mid]
        )
        modern = is_agent or summary is not None
        allowed = {r["source_id"] for r in links if r["method_id"] == mid}
        fallback, seen = [], set()
        for source_id in [*context["source_order"], *sorted(allowed)]:
            source = evidence.get(source_id)
            if source_id in allowed and source and source["source_id"] not in seen:
                seen.add(source["source_id"])
                fallback.append(source)
        baselines = {
            field: edit_evidence(fallback, accepted, field, is_agent=modern)
            for field in FIELDS
        }
        manual = compare_corrections(
            {}, [c for c in corrections if c["method_id"] == mid], baselines
        )
        if for_manage:
            fields = []
            for field, label in FIELDS.items():
                versions = history.get((mid, field), [])
                latest = versions[-1] if versions else None
                fields.append(
                    {
                        "key": field,
                        "label": label,
                        "history": versions,
                        "latest": latest,
                        "current": baselines[field],
                        "changed": bool(
                            latest
                            and latest["text"]
                            and edit_changed(latest["baseline"], baselines[field])
                        ),
                    }
                )
            management["methods"].append(
                {
                    "id": mid,
                    "title": methods[mid]["title"],
                    "sources": fallback,
                    "fields": fields,
                }
            )
        labels = dict(AGENT_LABELS) if modern else dict(METHOD_LABELS)
        # Manual field keys come from the legacy editor; agent kinds are singular.
        aliases = {"rewards": "reward", "probability": "rewardChance"} if modern else {}
        replaced = {
            labels.get(aliases.get(field, field), field): value
            for field, value in manual.items()
        }
        displayed = []
        for fact in accepted:
            label = labels.get(fact["kind"], fact["kind"])
            if label not in replaced:
                displayed.append(
                    {
                        "id": fact["id"],
                        "kind": fact["kind"],
                        "label": label,
                        "text": fact["text"],
                        "evidence": evidence[fact["source_id"]],
                        "manual": False,
                        "evidences": [
                            evidence[sid]
                            for sid in fact.get("source_ids", [fact["source_id"]])
                        ],
                    }
                )
        for label, value in replaced.items():
            displayed.append({"label": label, **value})
        sections.append(
            {
                "id": mid,
                "title": methods[mid]["title"],
                **status(mid),
                "periods": display_periods(mid),
                "facts": displayed,
                "summary_pending": not accepted,
                "originals": fallback if not accepted else [],
                "rule_sources": fallback if is_v2 else [],
                "own_source_ids": [
                    r["source_id"]
                    for r in links
                    if r["method_id"] == mid and r["role"] == "own"
                ],
                "org_summary": summary is not None,
                "is_v2": is_v2,
                "participation": periods.get((activity_id, mid), {}).get(
                    "participation", {}
                ),
                "own_sources": [
                    s
                    for s in fallback
                    if s["source_id"]
                    in {
                        evidence[r["source_id"]]["source_id"]
                        for r in links
                        if r["method_id"] == mid
                        and r["role"] == "own"
                        and r["source_id"] in evidence
                    }
                ]
                if is_v2
                else [],
                "table_fact_count": sum(
                    f["kind"] in TABLE_KINDS
                    and all(evidence[sid]["kind"] == "table" for sid in f["source_ids"])
                    for f in summary["facts"]
                )
                if summary
                else 0,
                "summary_status": summary["status"] if summary else None,
                "missing_information": summary["missing_information"]
                if summary
                else "",
                "has_images": any(
                    src["structure"].get("images") or src["structure"].get("image")
                    for src in fallback
                )
                if is_v2
                else False,
            }
        )

    def cited(value):
        if not value:
            return None
        source = evidence.get(value["source_id"])
        return {
            "source_id": value["source_id"],
            "text": source["text"] if source else "未載明／待確認",
            "evidence": source,
        }

    note = {
        "id": activity_id,
        "title": current["title"],
        **status(None),
        "official_url": current["official_url"]
        + "#:~:text="
        + quote(current["title"], safe="~!*'()").replace("-", "%2D"),
        "needs_reanalysis": current["needs_reanalysis"],
        "incomplete": is_agent and run != "complete",
        "eligibility": cited(context["eligibility"]),
        "shared_eligibility": cited(context["shared_eligibility"]),
        "makeup": [cited(v) for v in context["makeup"]],
        "related_notices": context.get("related_notices", []),
        "periods": display_periods("activity"),
        "announcement_period": whole
        if any(
            activity_state(with_announcement(values, whole), now)
            != activity_state(values, now)
            for values in periods.values()
        )
        else None,
        "methods": sections,
    }
    if for_infographic:
        # Opt-in catalog projection: existing note/API payloads stay unchanged.
        # Use the same current version and official ordering as search_catalog.
        note["reward_sources"] = evidence
        note["rewards"] = [
            dict(row)
            for row in connection.execute(
                select(m.rewards)
                .where(m.rewards.c.activity_version_id == current["version_id"])
                .order_by(
                    m.rewards.c.search_context["order"].as_integer(), m.rewards.c.id
                )
            ).mappings()
        ]
    attach_images(
        note,
        current["image_context"],
        evidence,
        image_records,
        template=current["payload"]["template"],
        links=links,
        is_v2=is_v2,
    )
    if for_display:
        from app.routine_ui import panel

        note["routine"] = panel(
            connection,
            activity_id,
            periods[(activity_id, None)].get("participation", {}),
        )
        attach_appearances(
            note, current["image_context"], evidence, image_records, links
        )
    if for_manage:
        active = {section["id"] for section in sections}
        for (mid, field), versions in history.items():
            latest = versions[-1]
            if mid not in active and latest["text"]:
                management["orphans"].append(
                    {**latest, "label": FIELDS.get(field, field)}
                )
        note["management"] = management
    image_owners = {}
    for link in links:
        source = evidence.get(link["source_id"])
        if source:
            image_owners.setdefault(source["source_id"], set()).add(link["method_id"])
    note["original_images"] = ordered_originals(
        [
            {
                **source,
                "method_ids": sorted(image_owners.get(source["source_id"], set())),
            }
            for source in evidence.values()
            if source["images"]
        ],
        context["source_order"],
    )
    if for_display:
        # Catalog period IDs may be agent aliases; compare canonical official IDs.
        period_sources = {
            scope: {
                kind: (evidence.get(source_id) or {}).get("source_id")
                for kind, source_id in values.items()
            }
            for scope, values in context["period_sources"].items()
        }
        note["display"] = present_note(note, context["source_order"], period_sources)
        for method in note["methods"]:
            view = note["display"]["methods"][method["id"]]
            view["originals"] = ordered_originals(
                [
                    *view["originals"],
                    *(
                        source
                        for source in note["original_images"]
                        if method["id"] in source["method_ids"]
                    ),
                ],
                context["source_order"],
            )
            if view.get("dated"):
                from app.summary_content import clause_kind

                view["originals"].sort(key=lambda s: bool(clause_kind(s["text"])))
        note["display"]["summary_originals"] = ordered_originals(
            [
                *note["display"]["summary_originals"],
                *(
                    source
                    for source in note["original_images"]
                    if not source["method_ids"]
                ),
            ],
            context["source_order"],
        )
    return note
