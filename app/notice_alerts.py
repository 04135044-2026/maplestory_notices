"""One-shot official notice alerts; preview is read-only unless --apply is given."""

import argparse
import json
import logging
import re
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert

from app import models as m
from app.config import Settings, postgres_url
from app.db import create_database
from app.discord_webhook import AlertSender, DiscordWebhook, RateLimited, message
from app.error_redaction import redact_error_message
from app.notice_alert_rules import extract_times, first_page, should_alert
from app.official_http import OfficialHTTP, fetch_announcement

logger = logging.getLogger(__name__)
ALERT_GATE = 160040
MAX_ATTEMPTS = 5


@contextmanager
def alert_gate(engine):
    with engine.connect() as connection:
        if connection.engine.url.database not in {"maple_py", "maple_test"}:
            raise ValueError("Notice alerts require maple_py or maple_test")
        acquired = connection.scalar(
            sa.text("SELECT pg_try_advisory_lock(:key)"), {"key": ALERT_GATE}
        )
        connection.commit()
        try:
            yield acquired
        finally:
            if acquired:
                try:
                    if connection.in_transaction():
                        connection.rollback()
                    released = connection.scalar(
                        sa.text("SELECT pg_advisory_unlock(:key)"), {"key": ALERT_GATE}
                    )
                    connection.commit()
                    if not released:
                        connection.invalidate()
                except BaseException:
                    connection.invalidate()
                    raise


def available(connection):
    if connection is None:
        return False
    schema = (
        connection.get_execution_options()
        .get("schema_translate_map", {})
        .get(None, "public")
    )
    inspector = sa.inspect(connection)
    return all(
        inspector.has_table(name, schema=schema)
        for name in ("notice_alerts", "notice_alert_state")
    )


def load(connection):
    if not available(connection):
        raise ValueError("請先升級至 0021_notice_alerts。")
    state = (
        connection.execute(
            sa.select(m.notice_alert_state).where(m.notice_alert_state.c.id == 1)
        )
        .mappings()
        .first()
    )
    rows = connection.execute(sa.select(m.notice_alerts)).mappings()
    return dict(state or {}), {r["url"]: dict(r) for r in rows}


def set_state(connection, **values):
    connection.execute(
        insert(m.notice_alert_state)
        .values(id=1, **values)
        .on_conflict_do_update(
            index_elements=[m.notice_alert_state.c.id],
            set_=values,
        )
    )


def observe(rows, candidates, baseline, now):
    changes = []
    for candidate in candidates:
        old = rows.get(candidate["url"])
        if old and old["current_title"] == candidate["title"]:
            continue
        row = {
            "url": candidate["url"],
            "current_title": candidate["title"],
            "published_date": candidate["published_date"],
            "first_seen_at": old["first_seen_at"] if old else now,
            "last_notified_title": old["last_notified_title"] if old else None,
            "last_sent_at": old["last_sent_at"] if old else None,
            "state": "pending"
            if not baseline and should_alert(candidate["title"])
            else "skipped",
            "attempts": 0,
            "last_error": None,
            "next_attempt_at": None,
            "is_update": bool(old and old["last_notified_title"]),
        }
        rows[row["url"]] = row
        changes.append(row)
    return changes


@contextmanager
def _check_errors(transactions, report, secrets, apply, clock):
    try:
        yield
    except Exception as error:
        safe = redact_error_message(error, secrets)
        logger.warning("Notice alert check failed: %s", safe)
        report["error"] = safe
        if apply:
            try:
                with transactions() as connection:
                    if available(connection):
                        set_state(connection, last_checked_at=clock(), last_error=safe)
            except Exception as storage_error:
                logger.warning(
                    "Notice alert error recording failed: %s",
                    redact_error_message(storage_error, secrets),
                )


def check_once(
    transactions,
    official_http,
    sender: AlertSender | None = None,
    *,
    gate,
    apply=False,
    clock=lambda: datetime.now(UTC),
    cancelled=lambda: False,
):
    """Keep the session gate across HTTP, with short transactions only."""
    report = {
        "mode": "apply" if apply else "preview",
        "baseline": False,
        "observed": 0,
        "would_send": [],
        "sent": 0,
        "failed": 0,
        "deferred": 0,
        "error": None,
    }
    secrets = getattr(sender, "redaction_secrets", ())
    try:
        with (
            gate() as acquired,
            _check_errors(transactions, report, secrets, apply, clock),
        ):
            if not acquired:
                return {**report, "busy": True}
            if cancelled():
                return {**report, "cancelled": True}
            now = clock()
            if now.tzinfo is None:
                raise ValueError("Notice alerts require a timezone-aware clock")
            with transactions() as connection:
                state, rows = load(connection)
            candidates = first_page(official_http, secrets=secrets)
            for candidate in candidates:
                candidate["title"] = redact_error_message(candidate["title"], secrets)
            baseline = not state.get("initialized_at")
            report.update(baseline=baseline, observed=len(candidates))
            changes = observe(rows, candidates, baseline, now)
            if apply:
                if sender is None:
                    raise ValueError("請設定 DISCORD_WEBHOOK_URL。")
                with transactions() as connection:
                    for row in changes:
                        connection.execute(
                            insert(m.notice_alerts)
                            .values(**row)
                            .on_conflict_do_update(
                                index_elements=[m.notice_alerts.c.url],
                                set_={k: v for k, v in row.items() if k != "url"},
                            )
                        )
                    set_state(
                        connection,
                        initialized_at=state.get("initialized_at") or now,
                        last_checked_at=now,
                        last_error=None,
                    )
            if baseline:
                return report
            pending = sorted(
                (
                    r
                    for r in rows.values()
                    if r["state"] == "pending" and r["attempts"] < MAX_ATTEMPTS
                ),
                key=lambda r: (r["first_seen_at"], r["url"]),
            )
            # A Discord rate limit applies to the whole destination, not just one row.
            if state.get("retry_until") and state["retry_until"] > now:
                return {
                    **report,
                    "deferred": len(pending),
                    "retry_until": state["retry_until"].isoformat(),
                }
            pending = [
                r
                for r in pending
                if not r["next_attempt_at"] or r["next_attempt_at"] <= now
            ]
            prepared = []
            detail_errors = {}
            for row in pending:
                if cancelled():
                    return {**report, "cancelled": True}
                times = []
                try:
                    detail = fetch_announcement(row["url"], official_http)
                    times = extract_times(detail["html"])
                except Exception as error:
                    safe = redact_error_message(error, secrets)
                    detail_errors[row["url"]] = safe
                    logger.warning("Notice alert detail unavailable: %s", safe)
                payload = {
                    "title": row["current_title"],
                    "times": times,
                    "published_date": row["published_date"],
                    "url": row["url"],
                    "is_update": row["is_update"],
                }
                prepared.append((row, payload))
            report["would_send"] = [
                {
                    "url": p["url"],
                    "title": p["title"],
                    "is_update": p["is_update"],
                    "message": message(**p),
                }
                for _, p in prepared
            ]
            if not apply:
                return report
            for index, (row, payload) in enumerate(prepared):
                if cancelled():
                    return {**report, "cancelled": True}
                attempt = row["attempts"] + 1
                with transactions() as connection:
                    connection.execute(
                        m.notice_alerts.update()
                        .where(m.notice_alerts.c.url == row["url"])
                        .values(
                            attempts=attempt,
                            state="failed" if attempt == MAX_ATTEMPTS else "pending",
                        )
                    )
                try:
                    sender.send(**payload)
                except Exception as error:
                    safe = redact_error_message(error, secrets)
                    logger.warning("Notice alert delivery failed: %s", safe)
                    limited = isinstance(error, RateLimited)
                    retry_at = None
                    if limited:
                        try:
                            retry_at = clock() + timedelta(seconds=error.retry_after)
                        except OverflowError:
                            retry_at = datetime.max.replace(tzinfo=UTC)
                    with transactions() as connection:
                        connection.execute(
                            m.notice_alerts.update()
                            .where(m.notice_alerts.c.url == row["url"])
                            .values(
                                state="failed"
                                if attempt == MAX_ATTEMPTS
                                else "pending",
                                last_error=safe,
                                next_attempt_at=retry_at,
                            )
                        )
                        if limited:
                            set_state(connection, retry_until=retry_at)
                    report["failed"] += 1
                    if limited:
                        report["deferred"] = len(prepared) - index - 1
                        report["retry_until"] = retry_at.isoformat()
                        break
                else:
                    with transactions() as connection:
                        connection.execute(
                            m.notice_alerts.update()
                            .where(m.notice_alerts.c.url == row["url"])
                            .values(
                                state="sent",
                                last_error=detail_errors.get(row["url"]),
                                next_attempt_at=None,
                                last_notified_title=row["current_title"],
                                last_sent_at=clock(),
                            )
                        )
                    report["sent"] += 1
            return report
        return report
    except Exception as error:
        safe = redact_error_message(error, secrets)
        logger.warning("Notice alert check failed: %s", safe)
        report["error"] = safe
        return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true", required=True)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument(
        "--database", choices=["maple_py", "maple_test"], default="maple_py"
    )
    parser.add_argument("--schema")
    args = parser.parse_args(argv)
    database = None
    try:
        if args.schema and (
            args.database != "maple_test"
            or not re.fullmatch(r"py_test_[0-9a-f]{32}", args.schema)
        ):
            raise ValueError("Private alert schemas require maple_test")
        settings = Settings()
        url = getattr(settings, args.database + "_database_url")
        if url is None:
            raise ValueError("Configure selected database URL")
        sender = None
        if settings.discord_webhook_url:
            sender = DiscordWebhook(settings.discord_webhook_url.get_secret_value())
        if args.apply and sender is None:
            raise ValueError("請設定 DISCORD_WEBHOOK_URL。")
        database = create_database(postgres_url(url, args.database))
        if args.schema:
            database.engine = database.engine.execution_options(
                schema_translate_map={None: args.schema}
            )

        @contextmanager
        def transactions():
            with database.engine.begin() as connection:
                if not args.apply:
                    connection.exec_driver_sql("SET TRANSACTION READ ONLY")
                yield connection

        result = check_once(
            transactions,
            OfficialHTTP(),
            sender,
            gate=lambda: alert_gate(database.engine),
            apply=args.apply,
        )
        print(json.dumps(result, ensure_ascii=False), flush=True)
        return 1 if result["error"] or result["failed"] else 0
    except Exception as error:
        print(json.dumps({"error": redact_error_message(error)}, ensure_ascii=False))
        return 1
    finally:
        if database:
            database.close()


if __name__ == "__main__":
    raise SystemExit(main())
