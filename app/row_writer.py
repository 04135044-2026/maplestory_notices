"""Persist prepared source rows; caller owns the serialized transaction."""

from sqlalchemy import case, func
from sqlalchemy.dialects.postgresql import insert

from app import models as m
from app.notice_rules import pin_rules


def write_rows(connection, rows, *, table_rewards=True):
    if any(
        rows.get(name)
        for name in (
            "routine_choices",
            "routine_matches",
            "watches",
            "correction_versions",
            "infographic_versions",
            "split_versions",
            "watch_sources",
            "notice_rule_versions",
            "notice_rule_upgrades",
            "method_summaries",
            "fact_sources",
            "hidden_notice_skips",
            "model_calls",
            "qa_questions",
            "qa_daily_usage",
            "notice_alerts",
            "notice_alert_state",
            "search_aliases",
            "search_category_terms",
            "reward_class_models",
            "reward_class_corrections",
            "reward_class_jobs",
            "cash_slot_corrections",
        )
    ):
        raise ValueError("Source row writes cannot include personal data")
    reward_report = {}
    if table_rewards:
        from app.reward_table_rows import enrich_rows

        rows, reward_report = enrich_rows(connection, rows)
    membership = {}
    for name in ("method_blocks", "facts", "rewards", "periods"):
        for row in rows.get(name, {}).values():
            if row["method_id"] is not None:
                membership[(row["method_id"], row["activity_version_id"])] = {
                    key: row[key]
                    for key in (
                        "method_id",
                        "activity_version_id",
                        "activity_id",
                        "snapshot_id",
                    )
                }
    rows = {**rows, "method_versions": membership}
    mutable = {"notices", "activities", "methods", "import_batches"}
    for table in m.metadata.sorted_tables:
        values = list(rows.get(table.name, {}).values())
        for start in range(0, len(values), 100):
            statement = insert(table).values(values[start : start + 100])
            if table.name in mutable:
                statement = statement.on_conflict_do_update(
                    index_elements=list(table.primary_key.columns),
                    set_={
                        c.name: statement.excluded[c.name]
                        for c in table.columns
                        if not c.primary_key
                    },
                )
            elif table.name == "periods":
                # Stable period IDs let older imports regain lost source presence.
                statement = statement.on_conflict_do_update(
                    index_elements=list(table.primary_key.columns),
                    set_={
                        "source_present": statement.excluded.source_present,
                        "search_context": statement.excluded.search_context,
                    },
                )
            elif table.name == "activity_versions":
                # Historical payloads are immutable except for missing display metadata.
                statement = statement.on_conflict_do_update(
                    index_elements=list(table.primary_key.columns),
                    set_={
                        "note_context": func.coalesce(
                            table.c.note_context, statement.excluded.note_context
                        ),
                        "watch_context": func.coalesce(
                            table.c.watch_context, statement.excluded.watch_context
                        ),
                        "image_context": func.coalesce(
                            table.c.image_context, statement.excluded.image_context
                        ),
                        "payload": case(
                            (
                                ~table.c.payload.has_key("page_title"),
                                table.c.payload.op("||")(
                                    func.jsonb_build_object(
                                        "page_title",
                                        statement.excluded.payload["page_title"],
                                    )
                                ),
                            ),
                            else_=table.c.payload,
                        ),
                    },
                )
            elif table.name in {"image_assets", "image_records"}:
                statement = statement.on_conflict_do_update(
                    index_elements=list(table.primary_key.columns),
                    set_={
                        c.name: func.coalesce(
                            table.c[c.name], statement.excluded[c.name]
                        )
                        for c in table.columns
                        if not c.primary_key and c.name != "content"
                    },
                )
            elif table.name == "rewards":
                statement = statement.on_conflict_do_update(
                    index_elements=list(table.primary_key.columns),
                    set_={"search_context": statement.excluded.search_context},
                )
            else:
                statement = statement.on_conflict_do_nothing()
            connection.execute(statement)
            if table.name == "notices":
                pin_rules(
                    connection, [r["id"] for r in values[start : start + 100]], "node"
                )
    for vid in reward_report.get("watch_versions", []):
        version = rows["activity_versions"][(vid,)]
        connection.execute(
            m.activity_versions.update()
            .where(m.activity_versions.c.id == vid)
            .values(watch_context=version["watch_context"])
        )
    if rows.get("activities"):
        from app.routine_store import refresh

        refresh(connection)
    return reward_report
