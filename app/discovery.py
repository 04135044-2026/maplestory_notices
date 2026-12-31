"""Single-notice fetching, pure preparation and serialized source persistence."""

import hashlib
import logging
import re
import traceback
import unicodedata
from datetime import date
from urllib.parse import urlsplit

from sqlalchemy import case, func, select, text
from sqlalchemy.dialects.postgresql import insert

from app import models as m
from app.node_backup.html import fingerprint, review_blocks
from app.notice_rules import effective_rule, pin_rules
from app.official_http import OfficialFormatError, OfficialHTTPError, fetch_announcement
from app.row_builder import build_rows
from app.row_writer import write_rows
from app.rule_splitting import split_notice

logger = logging.getLogger(__name__)
CHANGE = re.compile("延期|延長|提前|更正|勘誤|調整|補償|異常|修復|修正|問題|取消|暫停")
SHOP_TITLE = re.compile(
    "商城|販售|黃金蘋果|皇家美容|閃亮彗星|福袋|組合包|制裁|楓潮派對|橘子週年慶|臨時維護|改版維護|分段分流|已知問題|夢境收藏"
)
OUTCOMES = {
    "split": "拆分成功",
    "pending": "待整理",
    "unrecognized": "版型待確認",
    "related": "已保存異動比對",
    "unmatched": "未找到對應異動",
    "failed": "失敗",
    "unchanged": "未變更",
}
CHANGES = {"new": "新增", "updated": "來源已更新", "unchanged": "沒有變化"}


def classification(url, title):
    if SHOP_TITLE.search(title):
        return "related"
    if "例行維護" in title:
        return "routine"
    if urlsplit(url).hostname != "maplestory.beanfun.com" or re.search(
        "改版內容|版本更新內容|改版資訊", title
    ):
        return "version"
    return "related"


def apply_ignore_rule(result, previous, title):
    """Keep explicit choices and release title-rule ignores once matched."""
    if previous.get("ignored_by") == "title_rule" and result["outcome"] == "related":
        result.pop("ignored", None)
        result.pop("ignored_by", None)
    elif "ignored" in previous:
        result["ignored"] = previous["ignored"]
        if "ignored_by" in previous:
            result["ignored_by"] = previous["ignored_by"]
    elif result["outcome"] == "unmatched" and SHOP_TITLE.search(title):
        result.update(ignored=True, ignored_by="title_rule")
    return result


def category(url, kind):
    return (
        "其他"
        if kind != "version"
        else "版本公告"
        if urlsplit(url).hostname == "maplestory.beanfun.com"
        else "活動專頁"
    )


def published_date(value):
    match = re.match(r"^(\d{4})[/.-](\d{1,2})[/.-](\d{1,2})(?:$|[ T])", value or "")
    try:
        return date(*map(int, match.groups())) if match else None
    except ValueError:
        return None


def prepare_notice(url, detail, checked_at, snapshot_name=None, *, rule_version="node"):
    nid = fingerprint(url)[:24]
    title, html = detail["title"], detail["html"]
    kind = classification(url, title)
    name = snapshot_name or "discovered-" + fingerprint([url, html]) + ".html"
    notice = {
        "id": nid,
        "url": url,
        "title": title,
        "kind": kind,
        "published_date": published_date(detail.get("date")),
    }
    if not review_blocks(html)[1]:
        raise OfficialFormatError("官方來源缺少可核對的內容。")
    items = split_notice(notice, html, rule_version, allow_bulletin=False)
    for item in items:
        item["discoverySnapshot"] = name
    rows, _ = build_rows(
        notices={nid: notice},
        snapshot_data={
            name: {"notice_id": nid, "html": html.encode(), "captured_at": checked_at}
        },
        items=items,
        comparison_time=checked_at,
    )
    outcome = (
        "split"
        if items
        else "pending"
        if kind == "version" and urlsplit(url).hostname == "maplestory.beanfun.com"
        else "unrecognized"
        if kind == "version"
        else "unmatched"
    )
    return rows, {"outcome": outcome, "activities": [], "matches": []}


def activity_name(title):
    value = unicodedata.normalize("NFKC", title).strip()
    value = re.sub(r"^(?:新楓之谷|《\s*新楓之谷\s*》)\s*", "", value)
    if value.startswith("《") and "》" in value:
        value = value[1 : value.index("》")]
    # Treat only MMDD as a date; preserve a leading year in activity names.
    value = re.sub(
        r"^(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])"
        r"\s*(?:\([一二三四五六日天]\))?\s*",
        "",
        value,
    )
    while True:
        shorter = re.sub(r"(?:活動|追加|說明|更正|異動|公告)\s*$", "", value)
        if shorter == value:
            break
        value = shorter
    return re.sub(r"\s+", "", value)


def related_matches(html, activities, *, title=None):
    blocks = [block for _, block in review_blocks(html)[1]]

    def clean(value):
        return re.sub(r"\s+", "", value).lower()

    matches = []
    for index, block in enumerate(blocks):
        found = [
            a
            for a in activities
            if any(
                clean(name) in clean(block["text"])
                for name in (a["title"], a["payload"].get("page_title"))
                if name
            )
        ]
        if not found:
            continue
        section = (
            blocks[index + 1 : index + 7]
            if re.search(r"^[【〖].*[】〗](?:\s*NEW!*)?$", block["text"])
            else []
        )
        end = next(
            (
                i
                for i, part in enumerate(section)
                if re.search(r"^[【〖]|^[一二三四五六]+、", part["text"])
            ),
            len(section),
        )
        value = "\n".join(part["text"] for part in [block, *section[:end]])
        if CHANGE.search(value):
            matches.append(
                {
                    "id": block["id"],
                    "text": value,
                    "activities": [{"id": a["id"], "title": a["title"]} for a in found],
                }
            )
    if title is not None:

        def normalized(value):
            return re.sub(r"\s+", "", unicodedata.normalize("NFKC", value)).lower()

        name = normalized(activity_name(title))
        matched_ids = {a["id"] for match in matches for a in match["activities"]}
        found = [
            {"id": a["id"], "title": a["title"]}
            for a in activities
            if a["id"] not in matched_ids
            and name
            and any(
                name == normalized(value)
                for value in (a["title"], a["payload"].get("page_title"))
                if value
            )
        ]
        if found:
            matches.append(
                {
                    "id": "title",
                    "text": "\n".join(block["text"] for block in blocks),
                    "activities": found,
                }
            )
    return matches


def current_activities(connection):
    return list(
        connection.execute(
            select(
                m.activities,
                m.activity_versions.c.payload,
                m.activity_versions.c.id.label("version_id"),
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
            .where(m.activity_versions.c.payload["method_ids"] != [])
            .order_by(m.activities.c.catalog_order, m.activities.c.id)
        ).mappings()
    )


def record_import(connection, url, checked_at, detail, prepared, error, candidate=None):
    if connection.engine.url.database not in {"maple_py", "maple_test"}:
        raise ValueError("Official imports only accept maple_py or maple_test")
    if (
        connection.scalar(text("SELECT current_database()"))
        != connection.engine.url.database
    ):
        raise ValueError("Connected database does not match selected target")
    connection.execute(text("SELECT pg_advisory_xact_lock(160012)"))
    nid = fingerprint(url)[:24]
    old = (
        connection.execute(
            select(
                m.notices.c.title,
                m.notices.c.kind,
                m.notice_registry,
                effective_rule().label("rule_version"),
                m.notice_rule_versions.c.rule_version.label("base_rule_version"),
                select(m.source_snapshots.c.sha256)
                .where(m.source_snapshots.c.id == m.notice_registry.c.snapshot_id)
                .scalar_subquery()
                .label("snapshot_sha256"),
                select(m.notice_rule_upgrades.c.upgraded_at)
                .where(m.notice_rule_upgrades.c.notice_id == m.notices.c.id)
                .scalar_subquery()
                .label("upgraded_at"),
            )
            .select_from(
                m.notices.outerjoin(
                    m.notice_registry, m.notices.c.id == m.notice_registry.c.notice_id
                ).outerjoin(
                    m.notice_rule_versions,
                    m.notices.c.id == m.notice_rule_versions.c.notice_id,
                )
            )
            .where(m.notices.c.id == nid)
        )
        .mappings()
        .first()
    )
    title = detail["title"] if detail else old["title"] if old else "官方公告"
    kind = (
        classification(url, title)
        if detail
        else old["kind"]
        if old
        else classification(url, title)
    )
    attempts = (
        max(
            (old["attempts"] or 0) if old else 0,
            connection.scalar(
                select(func.max(m.notice_imports.c.attempt)).where(
                    m.notice_imports.c.notice_id == nid
                )
            )
            or 0,
        )
        + 1
    )
    rule_version = (old["rule_version"] or "node") if old else "v2"
    if (
        old
        and not error
        and old["snapshot_id"]
        and old["snapshot_sha256"]
        == hashlib.sha256(detail["html"].encode()).hexdigest()
    ):
        success = (
            connection.execute(
                select(m.notice_imports)
                .where(
                    m.notice_imports.c.notice_id == nid,
                    m.notice_imports.c.result["outcome"].astext != "failed",
                )
                .order_by(m.notice_imports.c.attempt.desc())
                .limit(1)
            )
            .mappings()
            .first()
        )
        previous_rule = success["result"].get("rule_version") if success else None
        if previous_rule is None:
            checked = success["checked_at"] if success else old["checked_at"]
            previous_rule = (
                (old["base_rule_version"] or "node")
                if old["upgraded_at"] and (not checked or old["upgraded_at"] > checked)
                else rule_version
            )
        if previous_rule == rule_version:
            result = dict(
                outcome="unchanged",
                activities=[],
                matches=[],
                rule_version=rule_version,
            )
            registry_result = dict(old["result"] or {})
            if kind == "related":
                apply_ignore_rule(registry_result, registry_result.copy(), title)
                apply_ignore_rule(result, registry_result, title)
            connection.execute(
                m.notice_registry.update()
                .where(m.notice_registry.c.notice_id == nid)
                .values(
                    checked_at=checked_at,
                    attempts=attempts,
                    result=registry_result,
                    published_date=old["published_date"]
                    or published_date(detail.get("date"))
                    or published_date((candidate or {}).get("date")),
                )
            )
            connection.execute(
                m.notice_imports.insert().values(
                    notice_id=nid,
                    attempt=attempts,
                    checked_at=checked_at,
                    snapshot_id=old["snapshot_id"],
                    result=result,
                )
            )
            if kind == "routine":
                from app.routine_store import refresh

                refresh(connection)
            return nid
    connection.execute(
        insert(m.notices)
        .values(id=nid, url=url, title=title, kind=kind)
        .on_conflict_do_update(
            index_elements=[m.notices.c.id],
            set_={"url": url, "title": title, "kind": kind},
        )
    )
    pin_rules(connection, [nid], rule_version)
    if not error:
        prepared = prepare_notice(url, detail, checked_at, rule_version=rule_version)
    activities = current_activities(connection) if not error else None
    matches = (
        related_matches(detail["html"], activities, title=title)
        if not error and kind == "related"
        else None
    )
    sid = None
    if detail:
        content = detail["html"].encode()
        name = "discovered-" + fingerprint([url, detail["html"]]) + ".html"
        sha = hashlib.sha256(content).hexdigest()
        known = (
            connection.execute(
                select(m.source_snapshots.c.id, m.source_snapshots.c.filename)
                .where(
                    m.source_snapshots.c.notice_id == nid,
                    m.source_snapshots.c.sha256 == sha,
                )
                .order_by(
                    case(
                        (
                            m.source_snapshots.c.id
                            == (old["snapshot_id"] if old else None),
                            0,
                        ),
                        (
                            m.source_snapshots.c.id.in_(
                                select(m.activities.c.snapshot_id).where(
                                    m.activities.c.notice_id == nid
                                )
                            ),
                            1,
                        ),
                        else_=2,
                    ),
                    m.source_snapshots.c.captured_at.desc().nullslast(),
                    m.source_snapshots.c.id,
                )
                .limit(1)
            )
            .mappings()
            .first()
        )
        if known:
            name = known["filename"]
            if (
                not error
                and name
                != next(iter(prepared[0]["source_snapshots"].values()))["filename"]
            ):
                prepared = prepare_notice(
                    url,
                    detail,
                    checked_at,
                    snapshot_name=name,
                    rule_version=rule_version,
                )
        sid = fingerprint([nid, name, sha])
        connection.execute(
            insert(m.source_snapshots)
            .values(
                id=sid,
                notice_id=nid,
                filename=name,
                sha256=sha,
                html=content,
                captured_at=checked_at,
            )
            .on_conflict_do_nothing()
        )
    result = (
        {"outcome": "failed", "activities": [], "matches": []} if error else prepared[1]
    )
    if error:
        result["message"] = error["public_message"]
        if error.get("http_status") is not None:
            result["http_status"] = error["http_status"]
    else:
        result["rule_version"] = rule_version
    if not error:
        rows, _ = prepared
        by_id = {a["id"]: a for a in activities}
        next_order = max((a["catalog_order"] or 0 for a in activities), default=-1) + 1
        unchanged = set()
        current_notice = [a for a in activities if a["notice_id"] == nid]
        imported_review = (
            connection.execute(
                select(m.imported_split_reviews).where(
                    m.imported_split_reviews.c.notice_id == nid
                )
            )
            .mappings()
            .first()
        )
        preserve_split = bool(current_notice) and (
            all(a["snapshot_id"] == sid for a in current_notice)
            or imported_review is not None
            and imported_review["snapshot_id"] != sid
        )
        if preserve_split and result["outcome"] == "split":
            # Unchanged official text also preserves historical manual boundaries.
            result["activities"] = [
                {"id": a["id"], "title": a["title"], "change": "unchanged"}
                for a in current_notice
            ]
            unchanged.update(a["id"] for a in rows["activities"].values())
        for activity in rows["activities"].values():
            prior = by_id.get(activity["id"])
            state = (
                "new"
                if prior is None
                else "unchanged"
                if prior["snapshot_id"] == sid
                else "updated"
            )
            if state == "unchanged":
                unchanged.add(activity["id"])
            activity["catalog_order"] = prior["catalog_order"] if prior else next_order
            if prior is None:
                next_order += 1
            if not preserve_split:
                result["activities"].append(
                    {"id": activity["id"], "title": activity["title"], "change": state}
                )
        # A source-only check must preserve Node's existing model results.
        for name in rows:
            if name == "activities":
                rows[name] = {
                    k: v for k, v in rows[name].items() if v["id"] not in unchanged
                }
            elif name == "image_links" and preserve_split:
                rows[name] = {
                    k: v for k, v in rows[name].items() if v["method_id"] is None
                }
            elif name in {
                "activity_versions",
                "activity_blocks",
                "methods",
                "method_blocks",
                "periods",
                "facts",
                "rewards",
            }:
                rows[name] = {
                    k: v
                    for k, v in rows[name].items()
                    if v["activity_id"] not in unchanged
                }
        if kind != "version":
            result["matches"] = (
                matches
                if matches is not None
                else related_matches(detail["html"], activities)
            )
            result["outcome"] = "related" if result["matches"] else "unmatched"
        write_rows(connection, rows)
    if kind == "related":
        apply_ignore_rule(result, (old["result"] or {}) if old else {}, title)
    publication = (
        published_date(detail.get("date"))
        if detail
        else published_date((candidate or {}).get("date"))
    )
    values = {
        "notice_id": nid,
        "checked_at": checked_at,
        "published_date": (old["published_date"] if old else None) or publication,
        "snapshot_id": sid or (old["snapshot_id"] if old else None),
        "attempts": attempts,
        "result": result,
    }
    connection.execute(
        insert(m.notice_registry)
        .values(**values)
        .on_conflict_do_update(
            index_elements=[m.notice_registry.c.notice_id],
            set_={k: v for k, v in values.items() if k != "notice_id"},
        )
    )
    connection.execute(
        m.notice_imports.insert().values(
            notice_id=nid,
            attempt=attempts,
            checked_at=checked_at,
            snapshot_id=sid,
            result=result,
            **(
                {k: error[k] for k in ("error_type", "error_message", "traceback")}
                if error
                else {}
            ),
        )
    )
    from app.manual_splits import reapply_splits

    reapply_splits(connection, checked_at, nid)
    if not error and (kind == "routine" or old and old["kind"] == "routine"):
        from app.routine_store import refresh

        refresh(connection)
    return nid


def capture_failure(cause):
    root = cause
    while root.__cause__ is not None:
        root = root.__cause__
    message = (
        str(cause)
        if isinstance(cause, (OfficialFormatError, OfficialHTTPError))
        else "官網連線逾時或未能取得頁面，請重試。"
        if isinstance(cause, OSError)
        else "公告匯入失敗，請重試；原始錯誤保留於技術細節。"
    )
    return {
        "error_type": type(root).__name__,
        "error_message": str(root),
        "traceback": traceback.format_exc(),
        "public_message": message,
        "http_status": getattr(cause, "status", None),
    }


def run_import(transactions, url, http, clock, candidate=None, *, on_record=None):
    """Save the source and import attempt, returning the notice ID."""
    checked_at = clock()
    detail = prepared = error = None
    try:
        detail = fetch_announcement(url, http)
        if candidate:
            detail = {
                **detail,
                "title": candidate.get("title") or detail["title"],
                "date": candidate.get("date") or detail.get("date"),
            }
        # Pin the rule choice under the write lock before running any rules.
        # Only source validation happens here, outside the write transaction.
        if not review_blocks(detail["html"])[1]:
            raise OfficialFormatError("官方來源缺少可核對的內容。")
    except Exception as cause:
        logger.exception("Official notice fetch/preparation failed")
        error = capture_failure(cause)
    try:
        with transactions() as connection:
            result = record_import(
                connection, url, checked_at, detail, prepared, error, candidate
            )
            if on_record:
                on_record(connection)
            return result
    except Exception as cause:
        logger.exception("Official notice persistence failed")
        if error:
            raise
        error = capture_failure(cause)
        with transactions() as connection:
            result = record_import(
                connection, url, checked_at, detail, None, error, candidate
            )
            if on_record:
                on_record(connection)
            return result


def recent_notices(connection):
    return list(
        connection.execute(
            select(m.notices, m.notice_registry)
            .join(m.notice_registry, m.notices.c.id == m.notice_registry.c.notice_id)
            .order_by(m.notice_registry.c.checked_at.desc(), m.notices.c.id)
            .limit(30)
        ).mappings()
    )


def notice_detail(connection, nid):
    entry = (
        connection.execute(
            select(
                m.notices,
                m.notice_registry,
                select(m.split_versions.c.id)
                .where(m.split_versions.c.notice_id == m.notices.c.id)
                .exists()
                .label("has_manual_split"),
            )
            .join(m.notice_registry, m.notices.c.id == m.notice_registry.c.notice_id)
            .where(m.notices.c.id == nid)
        )
        .mappings()
        .first()
    )
    if entry is None:
        return None
    imports = list(
        connection.execute(
            select(
                m.notice_imports,
                m.source_snapshots.c.captured_at,
                m.source_snapshots.c.filename,
            )
            .outerjoin(
                m.source_snapshots,
                m.notice_imports.c.snapshot_id == m.source_snapshots.c.id,
            )
            .where(m.notice_imports.c.notice_id == nid)
            .order_by(m.notice_imports.c.attempt.desc())
        ).mappings()
    )
    activities = list(
        connection.execute(
            select(m.activities.c.id, m.activities.c.title)
            .where(m.activities.c.notice_id == nid)
            .order_by(m.activities.c.catalog_order, m.activities.c.id)
        ).mappings()
    )
    snapshots = {}
    for attempt in imports:
        if attempt["snapshot_id"]:
            snapshots.setdefault(attempt["snapshot_id"], attempt)
    return {
        "entry": entry,
        "latest": imports[0],
        "imports": imports,
        "snapshots": list(snapshots.values()),
        "activities": activities,
    }


def error_message(attempt):
    if attempt["result"].get("message"):
        return attempt["result"]["message"]
    if attempt["error_type"] in {"OfficialHTTPError", "OfficialFormatError"}:
        return attempt["error_message"]
    if attempt["error_type"] in {
        "TimeoutError",
        "OSError",
        "ConnectionError",
        "SSLError",
        "gaierror",
    }:
        return "官網連線逾時或未能取得頁面，請重試。"
    return "公告匯入失敗，請重試；原始錯誤保留於技術細節。"
