"""Append summaries without changing official projections or personal baselines."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert

from app import models as m
from app.summary_content import (
    PROMPT_FROZEN_SHA256,
    SummaryOutput,
    fingerprint,
    prepare_input,
    validate_output,
)


def available(connection):
    schema = (
        connection.get_execution_options()
        .get("schema_translate_map", {})
        .get(None, "public")
    )
    return sa.inspect(connection).has_table("method_summaries", schema=schema)


def input_hash(payload):
    return fingerprint({**payload, "blocks": [b["text"] for b in payload["blocks"]]})


def citation_map(old, current):
    before, after = old["blocks"], current["blocks"]
    if len({b["id"] for b in before}) != len(before) or len(before) != len(after):
        raise ValueError("Ambiguous summary evidence")
    if [b["text"] for b in before] != [b["text"] for b in after]:
        raise ValueError("Summary evidence changed")
    return {a["id"]: b["id"] for a, b in zip(before, after, strict=True)}


def current_summary(connection, context):
    return current_summaries(connection, [context]).get(context["method_id"])


def current_summaries(connection, contexts, *, summary_table_available=None):
    """Resolve all current method summaries with a fixed query count."""
    if summary_table_available is None:
        summary_table_available = available(connection)
    if not contexts or not summary_table_available:
        return {}
    summaries = list(
        connection.execute(
            sa.select(m.method_summaries)
            .where(
                m.method_summaries.c.method_id.in_([c["method_id"] for c in contexts]),
            )
            .order_by(m.method_summaries.c.created_at.desc(), m.method_summaries.c.id)
        ).mappings()
    )
    chosen = {}
    for context in contexts:
        prepared = prepare_input(context)
        summary = next(
            (
                s
                for s in summaries
                if s["method_id"] == context["method_id"]
                and s["activity_id"] == context["activity_id"]
                and s["input_hash"] == prepared["input_hash"]
                and s["split_hash"] == context["split_hash"]
            ),
            None,
        )
        if summary is not None:
            chosen[context["method_id"]] = (summary, prepared)
    ids = [fid for s, _ in chosen.values() for fid in s["fact_ids"]]
    facts = {
        r["id"]: dict(r)
        for r in connection.execute(
            sa.select(m.facts).where(m.facts.c.id.in_(ids))
        ).mappings()
    }
    citations = {}
    for row in connection.execute(
        sa.select(m.fact_sources)
        .where(m.fact_sources.c.fact_id.in_(ids))
        .order_by(m.fact_sources.c.position)
    ).mappings():
        citations.setdefault(row["fact_id"], []).append(row["source_id"])
    result = {}
    for mid, (summary, prepared) in chosen.items():
        mapping = citation_map(summary["input"], prepared["input"])
        projected = []
        for fid in summary["fact_ids"]:
            sources = [mapping[sid] for sid in citations[fid]]
            projected.append(
                {**facts[fid], "source_id": sources[0], "source_ids": sources}
            )
        result[mid] = {
            **dict(summary),
            "facts": projected,
            "has_images": prepared["has_images"],
        }
    return result


def validate_record(record, context):
    if record.get("rule_version") != "v2" or record.get("prompt_version") != "org-v2":
        raise ValueError("Only frozen org-v2 summaries for v2 rules are accepted")
    if not record.get("terminal") or record.get("status") not in {
        "generated",
        "no_text",
    }:
        raise ValueError("Summary record is not completed")
    if any(
        record.get(k) != context[k] for k in ("notice_id", "activity_id", "method_id")
    ):
        raise ValueError("Summary scope differs from current method")
    if input_hash(record["input"]) != record["input_hash"]:
        raise ValueError("Summary input hash is invalid")
    prepared = prepare_input(context)
    if record["input_hash"] != prepared["input_hash"]:
        return None, "source_changed"
    if record["split_hash"] != context["split_hash"]:
        return None, "split_changed"
    if record["status"] == "no_text":
        if not prepared["no_text"] or record.get("facts"):
            raise ValueError("Invalid no-text summary")
        return {
            **prepared,
            "facts": [],
            "rejected_facts": [],
            "missing_information": "",
        }, None
    parsed = SummaryOutput.model_validate(record["output"])
    validated = validate_output(parsed, record["input"]["blocks"])
    if (
        validated["facts"] != record["facts"]
        or validated["missing_information"] != record["missing_information"]
    ):
        raise ValueError("Summary differs from validated model output")
    if not validated["facts"]:
        return validated, "no_valid_facts"
    mapping = citation_map(record["input"], prepared["input"])
    return {
        **prepared,
        **validated,
        "facts": [
            {**f, "block_ids": [mapping[bid] for bid in f["block_ids"]]}
            for f in validated["facts"]
        ],
    }, None


def insert_summary(connection, context, record, validated, now):
    output_hash = fingerprint(
        {k: validated[k] for k in ("facts", "missing_information")}
    )
    run_id = fingerprint(
        [
            context["method_id"],
            context["activity_version_id"],
            record["input_hash"],
            record["split_hash"],
            PROMPT_FROZEN_SHA256,
            output_hash,
            record["status"],
        ]
    )
    attempts = record["trace"]["generation_attempts"]
    successful = [a for a in attempts if a.get("success")]
    if record["status"] == "generated" and not successful:
        raise ValueError("Generated summary has no successful model trace")
    actual = successful[-1] if successful else {}
    connection.execute(
        insert(m.processing_runs)
        .values(
            id=run_id,
            snapshot_id=context["snapshot_id"],
            provider=actual.get("provider", "program"),
            model=actual.get("actual_model")
            or actual.get("configured_model", "no-text"),
            processed_at=now,
            input_version=PROMPT_FROZEN_SHA256,
            output_fingerprint=output_hash,
            outcome=record["status"],
        )
        .on_conflict_do_nothing()
    )
    binding = {
        k: context[k] for k in ("activity_id", "activity_version_id", "snapshot_id")
    }
    fids = []
    for index, fact in enumerate(validated["facts"]):
        fid = fingerprint([run_id, index])
        fids.append(fid)
        connection.execute(
            insert(m.facts)
            .values(
                id=fid,
                run_id=run_id,
                method_id=context["method_id"],
                **binding,
                source_id=fact["block_ids"][0],
                kind=fact["kind"],
                text=fact["text"],
            )
            .on_conflict_do_nothing()
        )
        for position, bid in enumerate(fact["block_ids"]):
            connection.execute(
                insert(m.fact_sources)
                .values(fact_id=fid, source_id=bid, position=position, **binding)
                .on_conflict_do_nothing()
            )
    connection.execute(
        insert(m.method_summaries)
        .values(
            id=run_id,
            run_id=run_id,
            method_id=context["method_id"],
            **binding,
            input_hash=record["input_hash"],
            split_hash=record["split_hash"],
            prompt_version="org-v2",
            prompt_hash=PROMPT_FROZEN_SHA256,
            status=record["status"],
            input=validated["input"],
            fact_ids=fids,
            missing_information=validated["missing_information"],
            trace={
                **record["trace"],
                "duration_seconds": record["duration_seconds"],
                "rejected_facts": validated["rejected_facts"],
            },
            created_at=now,
        )
        .on_conflict_do_nothing()
    )
    return run_id
