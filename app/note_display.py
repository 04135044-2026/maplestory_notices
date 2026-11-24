"""Pure HTML presentation of a note; the JSON facts remain unchanged."""

FACT_CATEGORIES = (
    ("參加資格",),
    ("參加期間", "領獎期間", "領獎期限", "開領時間", "效果到期"),
    ("步驟",),
    ("取得條件",),
    ("獎勵", "獎勵數量", "取得性質／機率", "機率"),
    ("限制",),
    ("費用", "成本", "付費條件"),
)
EMPTY_VALUES = {"", "公告未載明", "未載明／待確認"}


def ordered_originals(sources, source_order):
    """Deduplicate canonical block IDs, keeping their first catalog position."""
    order = {}
    for index, source_id in enumerate(source_order):
        order.setdefault(source_id, index)
    unique = {s["source_id"]: s for s in sources if s}
    return sorted(
        unique.values(),
        key=lambda s: (order.get(s["source_id"], len(source_order)), s["source_id"]),
    )


def present_note(note, source_order, period_sources=None):
    """Group periods with facts; deduplicate only full text with shared evidence."""
    period_sources = period_sources or {}
    rows = []

    def add(label, value):
        if value and value["text"].strip() not in EMPTY_VALUES:
            rows.append({**value, "label": label})

    add("參加資格", note["eligibility"])
    shared = note["shared_eligibility"]
    if shared and (
        not note["eligibility"] or shared["text"] != note["eligibility"]["text"]
    ):
        add("版本共用資格", shared)
    for period in note["periods"]:
        add(period["label"], period)
    for rule in note["makeup"]:
        add("補完規則", rule)

    categories = {
        label: rank for rank, labels in enumerate(FACT_CATEGORIES) for label in labels
    }
    activity_periods = [r for r in rows if "kind" in r]
    views = {}
    for method in note["methods"]:
        comparison_periods = [
            (p, period_sources.get(scope, {}).get(p["kind"]))
            for scope, values in (
                ("activity", activity_periods),
                (method["id"], method["periods"]),
            )
            for p in values
        ]
        groups, missing, duplicates = {}, [], []
        for period in method["periods"]:
            groups.setdefault(period["label"], {"periods": [], "facts": []})[
                "periods"
            ].append(period)
        for fact in method["facts"]:
            if fact["label"] == "待確認":
                missing.append(fact)
            elif (
                not fact["manual"]
                and fact["text"].strip()
                and any(
                    source_id is not None
                    and source_id == (fact.get("evidence") or {}).get("source_id")
                    and fact["label"].strip() == period["label"].strip()
                    and fact["text"].strip() in period["text"].strip()
                    for period, source_id in comparison_periods
                )
            ):
                duplicates.append(fact)
            else:
                groups.setdefault(fact["label"], {"periods": [], "facts": []})[
                    "facts"
                ].append(fact)
        # Stable sorting keeps first-seen labels within each category; facts retain
        # their original relative order within a label, including unknown labels.
        labels = sorted(
            groups, key=lambda label: categories.get(label, len(FACT_CATEGORIES))
        )
        views[method["id"]] = {
            "groups": [{"label": label, **groups[label]} for label in labels],
            "missing": missing,
            "duplicates": duplicates,
            "show_state": any(
                method[key] != note[key] for key in ("state", "expiring_soon")
            ),
            # A fact represented by a period row still contributes its evidence.
            "originals": ordered_originals(
                method["originals"]
                if method["summary_pending"]
                else [f.get("evidence") for f in method["facts"]],
                source_order,
            ),
        }
    return {
        "summary_rows": rows,
        "summary_originals": ordered_originals(
            [r.get("evidence") for r in rows], source_order
        ),
        "methods": views,
    }
