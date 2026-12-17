"""Manually driven, durable source batches with a nonblocking session gate."""

import time
from contextlib import contextmanager
from datetime import timedelta

from sqlalchemy import func, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert

from app import models as m
from app.discovery import OUTCOMES, published_date, run_import
from app.node_backup.html import OFFICIAL, fingerprint
from app.notice_list import collect_announcements
from app.notice_rules import pin_rules
from app.official_http import announcement_url
from app.source_tracking import database_tracking

BATCH_SIZE = 5
GATE_KEY = 160022
WRITE_KEY = 160012
ERROR_FIELDS = ("error_type", "error_message", "traceback", "public_message")


class DiscoveryBusy(Exception):
    pass


class MissingJob(Exception):
    pass


@contextmanager
def batch_gate(engine):
    with engine.connect() as connection:
        if connection.engine.url.database not in {"maple_py", "maple_test"}:
            raise ValueError("Discovery only accepts maple_py or maple_test")
        acquired = connection.scalar(
            text("SELECT pg_try_advisory_lock(:key)"), {"key": GATE_KEY}
        )
        connection.commit()
        if not acquired:
            raise DiscoveryBusy("正在處理中")
        try:
            # Only a session lock remains; no transaction spans HTTP or waits.
            yield connection
        finally:
            try:
                if connection.in_transaction():
                    connection.rollback()
                released = connection.scalar(
                    text("SELECT pg_advisory_unlock(:key)"), {"key": GATE_KEY}
                )
                connection.commit()
                if not released:
                    connection.invalidate()
            except BaseException:
                connection.invalidate()
                raise


def write_lock(connection):
    connection.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": WRITE_KEY})


def select_candidates(candidates, tracking, notices):
    tracked = {
        url
        for url, activities in tracking.items()
        if any(a["track"] for a in activities)
    }
    selected = {
        c["url"]: c
        for c in candidates
        if c["url"] not in tracking or c["url"] in tracked
    }
    known = {n["url"]: n for n in notices}
    for url in tracked:
        selected.setdefault(url, dict(known.get(url, {"url": url})))
    result = []
    for item in selected.values():
        try:
            url = announcement_url(item["url"])
        except ValueError:
            continue
        result.append({**item, "url": url})
    return sorted(
        result,
        key=lambda c: 0 if c.get("kind") == "version" or c["url"] == OFFICIAL else 1,
    )


def enqueue(connection, candidates, tracking, run_id, now, *, recheck_hours=6):
    existing = {
        j["notice_id"]: j for j in connection.execute(select(m.notice_jobs)).mappings()
    }
    added = 0
    successful = dict(
        connection.execute(
            select(
                m.notice_imports.c.notice_id, func.max(m.notice_imports.c.checked_at)
            )
            .where(m.notice_imports.c.result["outcome"].astext != "failed")
            .group_by(m.notice_imports.c.notice_id)
        ).all()
    )
    for candidate in candidates:
        url = candidate["url"]
        nid = fingerprint(url)[:24]
        current = existing.get(nid)
        tracked = any(a["track"] for a in tracking.get(url, []))
        if current and not (current["state"] == "done" and tracked):
            continue
        if (
            current
            and current["state"] == "done"
            and tracked
            and (
                nid in successful
                and now - successful[nid] < timedelta(hours=recheck_hours)
            )
        ):
            continue
        connection.execute(
            insert(m.notices)
            .values(
                id=nid,
                url=url,
                title=candidate.get("title") or url,
                kind=candidate.get("kind") or "related",
            )
            .on_conflict_do_update(
                index_elements=[m.notices.c.id],
                set_={
                    "title": candidate.get("title") or url,
                    "kind": candidate.get("kind") or "related",
                },
            )
        )
        pin_rules(connection, [nid], "v2")
        values = {
            "notice_id": nid,
            "run_id": run_id,
            "published_date": published_date(candidate.get("date")),
            "state": "pending",
            "priority": 0
            if candidate.get("kind") == "version" or url == OFFICIAL
            else 1,
            "queued_at": now,
            "updated_at": now,
            "attempts": current["attempts"] if current else 0,
            "saved": False,
            **dict.fromkeys(ERROR_FIELDS),
        }
        connection.execute(
            insert(m.notice_jobs)
            .values(**values)
            .on_conflict_do_update(
                index_elements=[m.notice_jobs.c.notice_id],
                set_={k: v for k, v in values.items() if k != "notice_id"},
            )
        )
        added += 1
    return added


def latest_import(connection, nid):
    return (
        connection.execute(
            select(
                m.notice_registry.c.snapshot_id,
                m.notice_imports.c.result,
                *[
                    m.notice_imports.c[name]
                    for name in ("error_type", "error_message", "traceback")
                ],
            )
            .select_from(
                m.notice_imports.outerjoin(
                    m.notice_registry,
                    m.notice_registry.c.notice_id == m.notice_imports.c.notice_id,
                )
            )
            .where(m.notice_imports.c.notice_id == nid)
            .order_by(m.notice_imports.c.attempt.desc())
            .limit(1)
        )
        .mappings()
        .one()
    )


def _process_batch(
    transactions,
    http,
    clock,
    *,
    retry_id=None,
    wait=time.sleep,
    limit=BATCH_SIZE,
    on_current=None,
):
    with transactions() as connection:
        query = (
            select(
                m.notice_jobs,
                m.notices.c.url,
                m.notices.c.title,
                m.notices.c.kind,
                m.notice_registry.c.published_date.label("source_date"),
            )
            .join(m.notices, m.notices.c.id == m.notice_jobs.c.notice_id)
            .outerjoin(
                m.notice_registry,
                m.notice_registry.c.notice_id == m.notice_jobs.c.notice_id,
            )
        )
        if retry_id:
            query = query.where(
                m.notice_jobs.c.notice_id == retry_id,
                m.notice_jobs.c.state.in_(["pending", "failed"]),
            )
        else:
            query = (
                query.where(m.notice_jobs.c.state == "pending")
                .order_by(
                    m.notice_jobs.c.priority,
                    m.notice_jobs.c.queued_at,
                    m.notice_jobs.c.notice_id,
                )
                .limit(limit)
            )
        jobs = [dict(j) for j in connection.execute(query).mappings()]
        if retry_id and not jobs:
            raise MissingJob("找不到待處理的公告工作。")
    results = []
    for job in jobs:
        nid = job["notice_id"]
        if on_current:
            on_current(dict(id=nid, title=job["title"], queued_at=job["queued_at"]))
        with transactions() as connection:
            prior = connection.scalar(
                select(m.notice_registry.c.snapshot_id).where(
                    m.notice_registry.c.notice_id == nid
                )
            )
        candidate = {
            "title": job["title"],
            "date": (job["published_date"] or job["source_date"]).isoformat()
            if (job["published_date"] or job["source_date"])
            else None,
        }
        for attempt in (1, 2):
            latest = {}
            retry = []

            def complete(
                connection,
                *,
                job=job,
                nid=nid,
                prior=prior,
                attempt=attempt,
                latest=latest,
                retry=retry,
            ):
                latest.update(dict(latest_import(connection, nid)))
                failed = latest["result"]["outcome"] == "failed"
                should_retry = (
                    attempt == 1
                    and failed
                    and latest["result"].get("http_status") in {502, 503, 504}
                )
                retry.append(should_retry)
                saved = latest["result"]["outcome"] != "failed"
                changed = (
                    saved
                    and latest["result"]["outcome"] != "unchanged"
                    and latest["snapshot_id"] != prior
                )
                write_lock(connection)
                connection.execute(
                    update(m.notice_jobs)
                    .where(m.notice_jobs.c.notice_id == nid)
                    .values(
                        state="pending"
                        if should_retry
                        else "failed"
                        if failed
                        else "done",
                        updated_at=clock(),
                        attempts=job["attempts"] + attempt,
                        saved=saved,
                        error_type=latest["error_type"] if failed else None,
                        error_message=latest["error_message"] if failed else None,
                        traceback=latest["traceback"] if failed else None,
                        public_message=latest["result"].get("message")
                        if failed
                        else None,
                    )
                )
                if not should_retry and job["run_id"] is not None:
                    connection.execute(
                        update(m.discovery_runs)
                        .where(m.discovery_runs.c.id == job["run_id"])
                        .values(
                            saved_count=m.discovery_runs.c.saved_count + int(saved),
                            changed_count=m.discovery_runs.c.changed_count
                            + int(changed),
                        )
                    )

            run_import(
                transactions,
                job["url"],
                http,
                clock,
                candidate=candidate,
                on_record=complete,
            )
            if retry[-1]:
                wait(0.3)
            else:
                break
        failed = latest["result"]["outcome"] == "failed"
        outcome = latest["result"]["outcome"]
        summary = (
            latest["result"].get("message", "公告匯入失敗")
            if failed
            else f"拆出 {len(latest['result']['activities'])} 個活動"
            if outcome == "split"
            else OUTCOMES[outcome]
        )
        results.append({"id": nid, "title": job["title"], "result": summary})
    return results


def process_batch(
    transactions,
    http,
    clock,
    gate,
    *,
    retry_id=None,
    wait=time.sleep,
    limit=BATCH_SIZE,
    on_current=None,
):
    """Public scheduler-ready operation; each invocation handles at most five jobs."""
    with gate():
        results = _process_batch(
            transactions,
            http,
            clock,
            retry_id=retry_id,
            wait=wait,
            limit=limit,
            on_current=on_current,
        )
        with transactions() as connection:
            remaining = connection.scalar(
                select(func.count())
                .select_from(m.notice_jobs)
                .where(m.notice_jobs.c.state == "pending")
            )
        return {"items": results, "remaining": remaining}


def check_notices(transactions, http, clock, gate, *, wait=time.sleep, recheck_hours=6):
    with gate():
        now = clock()
        report = collect_announcements(http, now)
        with transactions() as connection:
            write_lock(connection)
            _, tracking = database_tracking(connection, now)
            notices = list(connection.execute(select(m.notices)).mappings())
            selected = select_candidates(report["candidates"], tracking, notices)
            failure = report["failure"] or {}
            run_id = connection.scalar(
                m.discovery_runs.insert()
                .values(
                    checked_at=now,
                    start_date=report["start"],
                    end_date=report["end"],
                    pages=report["pages"],
                    candidate_count=len(report["candidates"]),
                    selected_count=0,
                    saved_count=0,
                    changed_count=0,
                    **{k: failure.get(k) for k in ERROR_FIELDS},
                )
                .returning(m.discovery_runs.c.id)
            )
            added = enqueue(
                connection, selected, tracking, run_id, now, recheck_hours=recheck_hours
            )
            connection.execute(
                update(m.discovery_runs)
                .where(m.discovery_runs.c.id == run_id)
                .values(selected_count=added)
            )
        return run_id


def remove_job(transactions, nid, clock, gate):
    with gate():
        with transactions() as connection:
            write_lock(connection)
            changed = connection.execute(
                update(m.notice_jobs)
                .where(
                    m.notice_jobs.c.notice_id == nid, m.notice_jobs.c.state == "failed"
                )
                .values(state="removed", updated_at=clock())
            ).rowcount
            if changed != 1:
                raise MissingJob("找不到失敗的公告工作。")


def discovery_progress(connection, current=None):
    run = (
        connection.execute(
            select(m.discovery_runs).order_by(m.discovery_runs.c.id.desc()).limit(1)
        )
        .mappings()
        .first()
    )
    scope = (
        or_(
            m.notice_jobs.c.run_id == run["id"],
            m.notice_jobs.c.state == "pending",
            m.notice_jobs.c.updated_at >= run["checked_at"],
        )
        if run
        else True
    )
    rows = list(
        connection.execute(
            select(m.notice_jobs, m.notices.c.title)
            .join(m.notices, m.notices.c.id == m.notice_jobs.c.notice_id)
            .where(scope)
        ).mappings()
    )
    pending = sum(r["state"] == "pending" for r in rows)
    failed = sum(r["state"] == "failed" for r in rows)
    recent = []
    if rows:
        attempts = m.notice_imports.alias("progress_attempts")
        for r in connection.execute(
            select(m.notice_imports.c.result, m.notices.c.title, m.notice_imports.c.id)
            .join(m.notices, m.notices.c.id == m.notice_imports.c.notice_id)
            .where(
                m.notice_imports.c.notice_id.in_(
                    [r["notice_id"] for r in rows if r["state"] != "pending"]
                ),
                m.notice_imports.c.attempt
                == select(func.max(attempts.c.attempt))
                .where(attempts.c.notice_id == m.notice_imports.c.notice_id)
                .scalar_subquery(),
                m.notice_imports.c.checked_at >= run["checked_at"] if run else True,
            )
            .order_by(
                m.notice_imports.c.checked_at.desc(), m.notice_imports.c.id.desc()
            )
            .limit(10)
        ).mappings():
            value = r["result"]
            recent.append(
                dict(
                    id=r["id"],
                    title=r["title"],
                    result=(
                        f"有更新，重新拆出 {len(value['activities'])} 個活動"
                        if value["outcome"] == "split"
                        else OUTCOMES[value["outcome"]]
                    ),
                )
            )
    tracked = 0
    if run:
        tracked = connection.scalar(
            select(func.count())
            .select_from(m.notice_jobs)
            .where(
                m.notice_jobs.c.run_id == run["id"],
                select(m.notice_imports.c.id)
                .where(
                    m.notice_imports.c.notice_id == m.notice_jobs.c.notice_id,
                    m.notice_imports.c.checked_at < run["checked_at"],
                )
                .exists(),
            )
        )
    total = len(rows)
    processed = total - pending
    return dict(
        active=bool(pending or current),
        processed=processed,
        total=total,
        percent=round(100 * processed / total) if total else 100,
        failed=failed,
        current_title=current["title"] if current else None,
        recent=recent,
        new_count=(run["selected_count"] - tracked) if run else 0,
        tracked_count=tracked,
    )


def discovery_view(connection, kind="version", page=1, ignored=None):
    """Four SELECTs, independent of the number of notices, jobs or runs."""
    kind = kind if kind in {"version", "related", "routine", "all"} else "version"
    show_ignored = kind == "related" and ignored == "1"
    try:
        page = max(1, int(page))
    except (ValueError, TypeError):
        page = 1
    source = m.notices.join(
        m.notice_registry, m.notices.c.id == m.notice_registry.c.notice_id
    )
    is_ignored = (m.notices.c.kind == "related") & func.coalesce(
        m.notice_registry.c.result["ignored"].as_boolean(), False
    )
    count_rows = connection.execute(
        select(m.notices.c.kind, func.count(), func.count().filter(is_ignored))
        .select_from(source)
        .group_by(m.notices.c.kind)
    ).all()
    saved_counts = {key: count for key, count, _ in count_rows}
    ignored_count = sum(count for _, _, count in count_rows)
    counts = {**saved_counts, "related": saved_counts.get("related", 0) - ignored_count}
    total = sum(saved_counts.values()) if kind == "all" else counts.get(kind, 0)
    if show_ignored:
        total += ignored_count
    pages = max(1, (total + 29) // 30)
    page = min(page, pages)
    query = select(
        m.notices,
        m.notice_registry,
        select(m.split_versions.c.id)
        .where(m.split_versions.c.notice_id == m.notices.c.id)
        .exists()
        .label("has_manual_split"),
        select(func.count(m.activities.c.id))
        .select_from(
            m.activities.join(
                m.activity_versions,
                (m.activity_versions.c.activity_id == m.activities.c.id)
                & (m.activity_versions.c.snapshot_id == m.activities.c.snapshot_id)
                & (
                    m.activity_versions.c.source_fingerprint
                    == m.activities.c.source_fingerprint
                )
                & (
                    m.activity_versions.c.result_fingerprint
                    == m.activities.c.result_fingerprint
                ),
            )
        )
        .where(
            m.activities.c.notice_id == m.notices.c.id,
            m.activity_versions.c.payload["method_ids"] != [],
        )
        .correlate(m.notices)
        .scalar_subquery()
        .label("activity_count"),
        select(
            func.coalesce(
                func.sum(
                    func.jsonb_array_length(m.activity_versions.c.payload["method_ids"])
                ),
                0,
            )
        )
        .select_from(
            m.activities.join(
                m.activity_versions,
                (m.activity_versions.c.activity_id == m.activities.c.id)
                & (m.activity_versions.c.snapshot_id == m.activities.c.snapshot_id)
                & (
                    m.activity_versions.c.source_fingerprint
                    == m.activities.c.source_fingerprint
                )
                & (
                    m.activity_versions.c.result_fingerprint
                    == m.activities.c.result_fingerprint
                ),
            )
        )
        .where(m.activities.c.notice_id == m.notices.c.id)
        .correlate(m.notices)
        .scalar_subquery()
        .label("method_count"),
    ).select_from(source)
    if kind != "all":
        query = query.where(m.notices.c.kind == kind)
    if kind == "related" and not show_ignored:
        query = query.where(~is_ignored)
    entries = list(
        connection.execute(
            query.order_by(
                m.notice_registry.c.published_date.desc().nullslast(),
                m.notice_registry.c.checked_at.desc(),
                m.notices.c.id,
            )
            .offset((page - 1) * 30)
            .limit(30)
        ).mappings()
    )
    run = (
        connection.execute(
            select(m.discovery_runs).order_by(m.discovery_runs.c.id.desc()).limit(1)
        )
        .mappings()
        .first()
    )
    jobs = list(
        connection.execute(
            select(m.notice_jobs, m.notices.c.title)
            .join(m.notices, m.notices.c.id == m.notice_jobs.c.notice_id)
            .where(m.notice_jobs.c.state.in_(["pending", "failed"]))
            .order_by(
                m.notice_jobs.c.priority,
                m.notice_jobs.c.queued_at,
                m.notice_jobs.c.notice_id,
            )
        ).mappings()
    )
    return {
        "entries": entries,
        "counts": counts,
        "saved_counts": saved_counts,
        "total": total,
        "ignored_count": ignored_count,
        "show_ignored": show_ignored,
        "kind": kind,
        "page": page,
        "pages": pages,
        "run": run,
        "pending_count": sum(j["state"] == "pending" for j in jobs),
        "failures": [j for j in jobs if j["state"] == "failed"],
    }
