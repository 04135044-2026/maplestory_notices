"""Record completed model attempts in separate short transactions, best effort."""

from datetime import datetime

import sqlalchemy as sa

from app import models as m
from app.error_redaction import redact_error_message
from app.notice_jobs import write_lock
from app.qa_keys import protect_payload


class QuestionCalls:
    def __init__(
        self,
        transactions,
        question_id,
        source,
        purpose="玩家問答",
        *,
        run_id_prefix="qa:",
    ):
        self.transactions, self.question_id, self.source = (
            transactions,
            question_id,
            source,
        )
        self.number = 0
        self.purpose = purpose
        self.run_id_prefix = run_id_prefix

    def __call__(self, attempt):
        self.number += 1
        attempt = protect_payload(attempt, self.source)
        usage = attempt.get("usage") or {}
        row = {
            "run_id": self.run_id_prefix + self.question_id,
            "target_key": "",
            "method_id": None,
            "attempt_number": self.number,
            "purpose": self.purpose,
            "key_source": self.source.kind,
            **{
                key: attempt.get(key)
                for key in [
                    "provider",
                    "configured_model",
                    "actual_model",
                    "fallback",
                    "retry",
                    "success",
                    "http_status",
                    "error_type",
                    "service_code",
                    "error_message",
                    "retry_delay_seconds",
                    "input_hash",
                    "input_chars",
                ]
            },
            **{
                key: usage.get(key)
                for key in ["input_tokens", "output_tokens", "total_tokens"]
            },
            "reasoning_tokens": (usage.get("output_token_details") or {}).get(
                "reasoning"
            ),
            "duration_ms": attempt["duration_seconds"] * 1000,
            "occurred_at": datetime.fromisoformat(attempt["started_at"]),
            "time_precision": "attempt_start",
        }
        if row["error_message"] is not None:
            row["error_message"] = redact_error_message(
                row["error_message"], (self.source.secret(),)
            )
        with self.transactions() as connection:
            if (
                connection.engine.url.database not in {"maple_test", "maple_py"}
                or connection.scalar(sa.text("SELECT current_database()"))
                != connection.engine.url.database
            ):
                raise ValueError("QA call writes require maple_test or maple_py")
            write_lock(connection)
            connection.execute(m.model_calls.insert().values(**row))
