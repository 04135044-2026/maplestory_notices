"""Date precision and activity states, evaluated at the caller's clock."""

import re
from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

from app.activity_titles import INLINE_PERIOD

LEGACY_PHASE = re.compile(
    r"^第[一二三四五六七八九十\d]+波[：:]\s*(?=(?:\d{4}/)?\d{1,2}/\d{1,2})"
)
PHASE = re.compile(
    r"^[\s└]*第[一二三四五六七八九十\d]+波[：:]\s*(?=(?:\d{4}/)?\d{1,2}/\d{1,2})"
)

SOURCE_DATE = re.compile(r"(?:(\d{4})/)?(\d{1,2})/(\d{1,2})(?:\s+(\d{1,2}):(\d{2}))?")
TAIPEI = ZoneInfo("Asia/Taipei")
DELIVERY = re.compile(
    r"將於\s*\d{4}/\d{1,2}/\d{1,2}(?:\s+\d{1,2}:\d{2})?"
    r"\s*(?:[（(][一二三四五六日天][）)]\s*)?前[^。；\n]{0,30}(?:派發|寄出|派至|發放)"
)


def endpoint(match, years, bounds=None):
    explicit, month, day, hour, minute = match.groups()
    possible = []
    for year in [explicit] if explicit else years:
        try:
            value = date(int(year), int(month), int(day)).isoformat()
        except ValueError:
            continue
        if (
            explicit
            or not bounds
            or bounds["start"]["date"] <= value <= bounds["end"]["date"]
        ):
            possible.append(value)
    if len(possible) != 1:
        return None
    uncertain = re.match(r"\s*維護[前後]", match.string[match.end() :])
    exact = None
    if hour is not None and not uncertain and int(hour) < 24 and int(minute) < 60:
        exact = int(
            datetime.fromisoformat(
                possible[0] + f"T{int(hour):02}:{minute}:00+08:00"
            ).timestamp()
            * 1000
        )
    return {"date": possible[0], "exact": exact}


def date_range(source, years, bounds=None):
    if not source:
        return {"source": source}
    value = re.sub(
        r"\s*[（(](?:\d{4}/)?\d{1,2}/\d{1,2}\s*(?:編輯|更新)[）)]\s*[。.]?$",
        "",
        source["text"],
    )
    matches = list(SOURCE_DATE.finditer(value))
    points = [endpoint(m, years, bounds) for m in matches]
    if not points or len(points) > 2 or any(p is None for p in points):
        return {"source": source}
    if len(points) == 2:
        return (
            {"start": points[0], "end": points[1], "source": source}
            if points[0]["date"] <= points[1]["date"]
            else {"source": source}
        )
    if DELIVERY.search(source["text"]) or re.search(
        r"截止|期限|為止|維護前|維持至|持續至|到期|可領取時間.*至|可領取時間.*~",
        source["text"],
    ):
        return {"end": points[0], "source": source}
    if re.search(r"開始|開放|開領|維護後|起", source["text"]):
        return {"start": points[0], "source": source}
    return {"source": source}


def timeline(item, method=None, *, strict_scope=True):
    sources, local = item["sources"], item.get("local", [])
    manual_ranges = (
        [
            s
            for s in local
            if re.fullmatch(
                r"\d{4}/\d{1,2}/\d{1,2}(?:\s+\d{1,2}:\d{2})?\s*[~～]\s*\d{4}/\d{1,2}/\d{1,2}(?:\s+\d{1,2}:\d{2})?",
                s["text"],
            )
            and not re.search(r"1900/.*2100/", s["text"])
        ]
        if item.get("template") == "manual-v1"
        else []
    )
    manual = manual_ranges[0] if len(manual_ranges) == 1 else None
    version = next(
        (s for s in sources if s.get("scope", "").startswith("版本共用期間")), manual
    )
    # Manual projection supplies the original rule tree's date context without
    # changing selected source roles. Parsing rules remain the same.
    if (
        version is None
        and item.get("period_rule") == "v2"
        and not item.get("id", "").startswith("agent-")
    ):
        version = item.get("period_version")
    years = list(
        dict.fromkeys(re.findall(r"(\d{4})/", (version or {}).get("text", "")))
    )
    shared = date_range(version, [])
    bounds = (
        shared
        if shared.get("start")
        and shared.get("end")
        and not re.search(r"1900/.*2100/", (version or {}).get("text", ""))
        else None
    )
    source_years = years if bounds else []
    modern = item.get("period_rule") == "v2" and not item.get("id", "").startswith(
        "agent-"
    )

    infer_years = modern and bool(
        re.search(r"1900/.*2100/", (version or {}).get("text", ""))
    )

    def parse(source, limits=bounds):
        value = date_range(source, source_years, limits)
        if infer_years and not bounds and not (value.get("start") or value.get("end")):
            from app.period_reference import inferred_range

            return inferred_range(source, item.get("period_reference"))
        return value

    own = [s for s in sources if s["id"] in method["sourceIds"]] if method else local
    if modern and method is None:
        method_sources = {
            bid for child in item.get("methods", []) for bid in child["sourceIds"]
        }
        own = own + [
            s
            for s in sources
            if s["id"] in method_sources
            and s["text"] == item.get("title")
            and INLINE_PERIOD.fullmatch(s["text"])
        ]

    def normalized(s):
        return re.sub(r"^[^\w]+", "", s["text"])

    local_date = next(
        (
            s
            for s in own
            if re.match(
                r"^(?:活動(?:日期|時間)|參加(?:期間|時間|期限)|活動從\d)", normalized(s)
            )
            or modern
            and INLINE_PERIOD.fullmatch(s["text"])
        ),
        None,
    )
    if local_date is None and method:
        local_date = next(
            (s for s in sources if s["id"] == method.get("dateSourceId")), None
        )
    claim_sources = own
    if strict_scope and method and item.get("template") == "beanfun-event-layout-v1":
        # A saved manual parent section can include a child's ranking deadline.
        # A child's deadline cannot extend the parent's mini-game participation.
        claim_sources = [
            s
            for s in own
            if " › " not in s.get("scope", "")
            or s["scope"].split(" › ")[-1] == method["title"]
        ]
    local_claim = next(
        (
            s
            for s in claim_sources
            if not s.get("rows")
            and (
                re.match(
                    r"^(?:領獎|獎勵領取|領取|(?:排行|排名)獎勵可領取)(?:期間|時間|期限|截止)",
                    normalized(s),
                )
                or re.search(r"可領取時間為|可以領取排名獎勵", s["text"])
            )
        ),
        None,
    )
    effect = next(
        (
            s
            for s in own
            if not s.get("rows")
            and re.search(r"(?:Buff|效果).*(?:維持至|持續至|到期)", s["text"], re.I)
        ),
        None,
    )
    local_open = next(
        (
            s
            for s in own
            if re.search(
                r"^(?:開領|開放領取|獎勵開放領取)|(?:可在|可以在)\d{1,2}/\d{1,2}維護後領取",
                s["text"],
            )
        ),
        None,
    )
    base = timeline(item, strict_scope=strict_scope) if method else None
    selected = local_date or item.get("date") or manual
    permanent = bool(
        re.fullmatch(
            r"活動(?:日期|時間)[：:]\s*永久[。.]?", (selected or {}).get("text", "")
        )
        or re.search(r"1900/.*2100/", (selected or {}).get("text", ""))
    )
    if permanent:
        participation = {"source": selected, "permanent": True}
        if modern and re.search(r"1900/.*2100/", selected["text"]):
            deadlines = [
                date_range(s, [])
                for s in sources
                if not s.get("rows")
                and (
                    DELIVERY.search(s["text"])
                    or re.match(
                        r"^(?:領獎|獎勵領取|領取)(?:期間|時間|期限|截止)", normalized(s)
                    )
                )
            ]
            deadlines = [p for p in deadlines if p.get("end")]
            if deadlines:
                participation = {
                    **max(deadlines, key=lambda p: p["end"]["date"]),
                    "deadline_only": True,
                }
    elif selected:
        participation = parse(selected)
    elif item.get("template") == "beanfun-event-layout-v1" and not item.get(
        "noSharedPeriod"
    ):
        participation = shared
    else:
        participation = {"source": selected}
    if not method and item.get("noSharedPeriod") and not selected:
        transfer = next(
            (
                s
                for s in sources
                if not s.get("rows")
                and re.search(
                    r"\d{4}年\d{1,2}月\d{1,2}日之後.*最後可轉移時間為\d{4}年\d{1,2}月\d{1,2}日",
                    s["text"],
                )
            ),
            None,
        )
        if transfer:
            participation = date_range(
                {
                    **transfer,
                    "text": re.sub(
                        r"(\d{4})年(\d{1,2})月(\d{1,2})日",
                        r"\1/\2/\3",
                        transfer["text"],
                    ),
                },
                [],
            )
            participation["source"] = transfer
    if (
        selected
        and (selected in own or modern and not method and selected == item.get("date"))
        and re.fullmatch(r"活動(?:日期|時間)[：:]", selected["text"])
    ):
        phases = []
        phase_sources = own if selected in own else sources
        for source in phase_sources[phase_sources.index(selected) + 1 :]:
            if not (PHASE if modern else LEGACY_PHASE).search(source["text"]):
                break
            phases.append(parse(source))
        if phases and all(p.get("start") and p.get("end") for p in phases):
            participation = {"source": selected, "phases": phases}
            if modern:
                participation["phase_rule"] = "v2"
            if all(
                not i
                or (
                    date.fromisoformat(p["start"]["date"])
                    - date.fromisoformat(phases[i - 1]["end"]["date"])
                ).days
                == 1
                for i, p in enumerate(phases)
            ):
                participation.update(start=phases[0]["start"], end=phases[-1]["end"])
    if method and not local_date:
        participation = (
            {} if method.get("inheritParticipation") is False else base["participation"]
        )
    if (
        method
        and local_date
        and participation.get("start")
        and not participation.get("end")
        and base["participation"].get("end")
        and participation["start"]["date"] <= base["participation"]["end"]["date"]
        and re.search(r"開始|維護後", local_date["text"])
    ):
        participation = {**participation, "end": base["participation"]["end"]}
    deadline_bounds = (
        None
        if item.get("template") == "beanfun-event-layout-v1" and len(years) == 1
        else bounds
    )
    claim = (
        parse(local_claim, deadline_bounds)
        if local_claim
        else {**(base or {}).get("claim", {"source": None})}
    )
    if local_open and not local_claim:
        claim.pop("start", None)
    if (
        claim.get("end")
        and not claim.get("start")
        and re.search("自活動開始|為活動開始", (local_claim or {}).get("text", ""))
        and participation.get("start")
    ):
        claim["start"] = participation["start"]
    opening = (
        parse(local_open)
        if local_open
        else {"source": None}
        if local_claim and claim.get("start")
        else (base or {}).get("opening", {"source": None})
    )
    return {
        "participation": participation,
        "claim": claim,
        "opening": opening,
        "deferredClaim": bool(
            (base or {}).get("deferredClaim")
            or any(
                not s.get("rows")
                and re.search(
                    r"(?:活動|賽季|期間|排名|排行|統計)(?:結束|結算|統計)後[^。；\n]{0,100}(?:領取|領獎|發放|給予)|(?:領取|領獎|發放)(?:時間|日期|方式)?[^。；\n]{0,30}另行(?:公告|通知|公布)",
                    s["text"],
                )
                for s in own
            )
        ),
        "effect": parse(effect, deadline_bounds),
    }


def compare(point, now, *, date_only_today=0):
    """Compare at source precision. Exact ties always return zero."""
    if not point:
        return None
    if now.tzinfo is None:
        raise ValueError("The query clock must include a timezone")
    if point.get("exact") is not None:
        value = now.timestamp() * 1000 - point["exact"]
        return (value > 0) - (value < 0)
    today = now.astimezone(TAIPEI).date().isoformat()
    if today == point["date"]:
        return date_only_today
    return -1 if today < point["date"] else 1


def _before_end(point, now):
    # A date-only deadline is still ahead throughout its Taipei calendar day.
    return compare(point, now, date_only_today=-1) == -1


def _activity_state(periods, now):
    participation, claim, opening = (
        periods.get(k, {}) for k in ("participation", "claim", "opening")
    )
    if participation.get("permanent"):
        return "進行中"
    if participation.get("deadline_only"):
        return "已結束" if compare(participation.get("end"), now) == 1 else "進行中"
    phases = participation.get("phases", [])
    if (
        phases
        and participation.get("phase_rule") == "v2"
        and not participation.get("start")
    ):
        for phase in phases:
            if compare(phase.get("start"), now) in (0, 1) and compare(
                phase.get("end"), now
            ) in (-1, 0):
                return "進行中"
        if compare(phases[0].get("start"), now) == -1:
            return "尚未開始"
        if compare(phases[-1].get("end"), now) != 1:
            return "尚未開始"
        participation = {**participation, "end": phases[-1]["end"]}
    start = compare(participation.get("start"), now)
    # A lone participation deadline cannot establish an active period today.
    end = compare(
        participation.get("end"),
        now,
        date_only_today=-1 if start is not None else None,
    )
    claim_start = compare(claim.get("start") or opening.get("start"), now)
    claim_end = compare(claim.get("end"), now, date_only_today=-1)
    if start == -1:
        return "尚未開始"
    if start is not None and start >= 0 and end == -1:
        return "進行中"
    if end is not None and end >= 0:
        if claim_start == -1:
            return "尚未開領"
        if claim_end == -1 and (
            not (claim.get("start") or opening.get("start")) or claim_start is not None
        ):
            return "仍可領獎"
        if (
            claim.get("source")
            and claim_end is None
            or opening.get("source")
            and not claim.get("source")
        ):
            return "時間待確認"
        return "已結束"
    return "時間待確認"


def activity_state(periods, now):
    """Keep explicit timelines authoritative; expire unknowns from the notice."""
    if periods.get("participation", {}).get("recurrence_pending"):
        return "時間待確認"
    state = _activity_state(periods, now)
    participation = periods.get("participation", {})
    whole = periods.get("announcement")
    if (
        state != "時間待確認"
        or not whole
        or (
            (participation.get("start") or participation.get("end"))
            and not (
                participation.get("start")
                and participation.get("end")
                and compare(participation["end"], now) == 1
            )
        )
        or participation.get("permanent")
        or participation.get("phases")
        or any(
            periods.get(k, {}).get(side)
            for k in ("claim", "opening")
            for side in ("start", "end")
        )
    ):
        return state
    if compare(whole.get("end"), now) != 1:
        return state
    claim, opening = periods.get("claim", {}), periods.get("opening", {})
    unreadable = (claim.get("source") and not claim.get("end")) or (
        opening.get("source") and not opening.get("start")
    )
    deadline = (
        datetime.fromtimestamp(whole["end"]["exact"] / 1000, TAIPEI).date()
        if whole["end"].get("exact") is not None
        else date.fromisoformat(whole["end"]["date"])
    )
    if unreadable and (now.astimezone(TAIPEI).date() - deadline).days < 30:
        return state
    return "已結束"


FIXED_NOW = datetime(2026, 10, 22, 4, tzinfo=UTC)


def _current_period_query():
    from sqlalchemy import select

    from app import models as m

    current = m.activities.join(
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
    ).join(m.periods, m.activity_versions.c.id == m.periods.c.activity_version_id)
    return select(m.periods).select_from(current).where(m.periods.c.reward_id.is_(None))


def _restore_timelines(rows, require_search=False):
    results = {}
    for row in rows:
        if row["source_present"] is None:
            raise ValueError("Replay the Node backup to restore period source presence")
        context = row["search_context"]
        if require_search and context is None:
            raise ValueError("Replay the Node backup to restore search context")
        context = context or {}
        result = results.setdefault((row["activity_id"], row["method_id"]), {})
        if row["kind"] in result:
            raise ValueError("Ambiguous current period records")
        result[row["kind"]] = {
            **row["data"],
            "source": {"id": row["source_id"], "text": context.get("source_text", "")}
            if row["source_present"]
            else None,
        }
        if "phases" in result[row["kind"]]:
            result[row["kind"]]["phases"] = [
                {**phase, "source": {"text": text}}
                for phase, text in zip(
                    row["data"]["phases"],
                    context.get("phase_sources", [""] * len(row["data"]["phases"])),
                    strict=True,
                )
            ]
        if row["kind"] == "participation":
            result["deferredClaim"] = context.get("deferred_claim", False)
    return results


def database_timelines(connection, *, require_search=False, official_only=False):
    """Batch current timelines and anchors, excluding reward/history rows."""
    from app.recurrence_store import evidence_query, load

    rows = list(
        connection.execute(
            evidence_query(_current_period_query(), connection)
        ).mappings()
    )
    return load(
        connection,
        _restore_timelines(rows, require_search),
        rows=rows,
        official_only=official_only,
    )


def database_timeline(
    connection, activity_id, method_id=None, *, supplement_notice=True
):
    """Load current periods. Source presence is context, not verified evidence."""
    from app import models as m

    # A single method also needs its parent's current dates for frozen choices.
    scope = m.periods.c.method_id.is_(None)
    if method_id is not None:
        scope = scope | (m.periods.c.method_id == method_id)
    query = _current_period_query().where(m.periods.c.activity_id == activity_id, scope)
    if supplement_notice:
        query = (
            query.add_columns(
                m.source_snapshots.c.html.label("notice_html"),
                m.notice_registry.c.published_date,
            )
            .join(
                m.source_snapshots,
                m.activities.c.snapshot_id == m.source_snapshots.c.id,
            )
            .outerjoin(
                m.notice_registry,
                m.activities.c.notice_id == m.notice_registry.c.notice_id,
            )
        )
    from app.recurrence_store import evidence_query

    rows = list(connection.execute(evidence_query(query, connection)).mappings())
    values = _restore_timelines(rows)
    if (activity_id, method_id) not in values:
        raise LookupError("No current periods for this activity or method")
    from app.recurrence_store import load

    result = load(connection, values, rows=rows)[(activity_id, method_id)]
    if supplement_notice:
        from app.notice_periods import announcement_period, with_announcement

        result = with_announcement(
            result,
            announcement_period(
                bytes(rows[0]["notice_html"]).decode("utf-8"), rows[0]["published_date"]
            ),
        )
    return result


def database_state(
    connection, activity_id, now, method_id=None, *, supplement_notice=True
):
    """Compute state at the supplied clock using only current database periods."""
    return activity_state(
        database_timeline(
            connection, activity_id, method_id, supplement_notice=supplement_notice
        ),
        now,
    )


def expiring_soon(periods, state, now):
    """Display flag only: use the active participation or remaining claim deadline."""
    if now.tzinfo is None:
        raise ValueError("The display clock must include a timezone")
    kind = {"進行中": "participation", "仍可領獎": "claim"}.get(state)
    if kind is None:
        return False
    end = periods.get(kind, {}).get("end")
    if not end:
        return False
    if end.get("exact") is not None:
        if end["exact"] / 1000 < now.timestamp():
            return False
        deadline = datetime.fromtimestamp(end["exact"] / 1000, TAIPEI).date()
    elif end.get("date"):
        deadline = date.fromisoformat(end["date"])
    else:
        return False
    remaining_days = (deadline - now.astimezone(TAIPEI).date()).days
    return 0 <= remaining_days <= 7


def reward_availability(periods, now):
    claim, opening, participation = (
        periods.get(k, {}) for k in ("claim", "opening", "participation")
    )

    def started(point):
        order = compare(point, now)
        return order is not None and order >= 0

    if (
        not claim.get("source")
        and not claim.get("end")
        and not opening.get("source")
        and not opening.get("start")
    ):
        if periods.get("deferredClaim"):
            return None
        if participation.get("permanent") or any(
            started(p.get("start")) and _before_end(p.get("end"), now)
            for p in participation.get("phases", [participation])
        ):
            return "participation"
        return None
    if opening.get("source") and not opening.get("start"):
        return None
    starts = [p for p in (claim.get("start"), opening.get("start")) if p]
    if not starts and participation.get("start"):
        starts = [participation["start"]]
    return (
        "claim"
        if starts
        and all(started(p) for p in starts)
        and _before_end(claim.get("end"), now)
        else None
    )


def period_text(period, *, now=None):
    """Render the stored date precision without inventing a time of day."""
    if period.get("recurrence"):
        from app.recurrence_store import label

        return label(period, now or datetime.now(TAIPEI))
    if period.get("permanent"):
        return "常駐活動"
    if period.get("phases"):
        if period.get("confirmed_time"):
            lines = []
            for i, part in enumerate(period["phases"], 1):
                match = PHASE.search((part.get("source") or {}).get("text", ""))
                name = (
                    re.sub(r"^[\s└]*|[：:]\s*$", "", match[0]) if match else f"第{i}波"
                )
                lines.append(name + " " + period_text(part))
            return "\n".join(lines)
        if period.get("phase_rule") == "v2":
            return "\n".join(
                re.sub(r"^[\s└]*|[：:]\s*$", "", PHASE.search(p["source"]["text"])[0])
                + " "
                + p["start"]["date"].replace("-", "/")
                + " ～ "
                + p["end"]["date"].replace("-", "/")
                for p in period["phases"]
            )
        return "；".join(
            (
                PHASE.search((p.get("source") or {}).get("text", ""))[0]
                if PHASE.search((p.get("source") or {}).get("text", ""))
                else ""
            )
            + period_text(p)
            for p in period["phases"]
        )
    if not period.get("source") and not (
        period.get("confirmed_time") or period.get("after_maintenance")
    ):
        return "公告未載明"
    points = [p for p in (period.get("start"), period.get("end")) if p]
    source = (period.get("source") or {}).get("text", "")
    if not points:
        # Imported agent sources can already contain the generated date label.
        # Clean repeated leading labels without changing evidence or parsing.
        prefix = re.match(
            r"^(活動日期|活動時間|參加期間|領獎期間|開領(?:時間)?|效果到期)[：:]\s*",
            source,
        )
        if prefix:
            rest = source[prefix.end() :]
            repeated = re.compile(re.escape(prefix[1]) + r"[：:]\s*")
            while match := repeated.match(rest):
                rest = rest[match.end() :]
            source = source[: prefix.end()] + rest
        return source + "（時間待確認）"
    labels = []
    for i, point in enumerate(points):
        day = point["date"]
        label = (day[5:] if i and day[:4] == points[0]["date"][:4] else day).replace(
            "-", "/"
        )
        if point.get("exact") is not None:
            label += datetime.fromtimestamp(point["exact"] / 1000, TAIPEI).strftime(
                " %H:%M"
            )
        elif not i and period.get("after_maintenance"):
            label += " 維護後"
        labels.append(label)
    result = " ～ ".join(labels)
    if (
        period.get("after_maintenance")
        and period.get("end", {}).get("exact") is not None
    ):
        return result
    if period.get("confirmed_time") and any(p.get("exact") is None for p in points):
        return result + "（時刻未載明）"
    if any(p.get("exact") is None for p in points):
        result += (
            f"（{source}，時刻待確認）"
            if re.search("維護[前後]", source)
            else "（時刻未載明）"
        )
    return result
