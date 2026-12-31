"""Relational evidence and provenance model; temporal states are never persisted."""

import sqlalchemy as sa
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects.postgresql import JSONB

from app.cash_slot_schema import correction_table, reference_table
from app.infographic_storage import storage_tables
from app.recurrence_schema import table as recurrence_table
from app.reward_class_schema import job_table
from app.reward_class_schema import tables as reward_class_tables
from app.reward_classes import FINE_CLASSES
from app.routine_schema import tables as routine_tables
from app.summary_job_schema import tables as summary_job_tables

metadata = sa.MetaData(
    naming_convention={
        "pk": "pk_%(table_name)s",
        "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
        "uq": "uq_%(table_name)s_%(column_0_name)s",
        "ck": "ck_%(table_name)s_%(constraint_name)s",
    }
)


def identifier(name="id", **kwargs):
    return sa.Column(name, sa.Text, **kwargs)


reward_class_models, reward_class_corrections = reward_class_tables(metadata)
reward_class_jobs = job_table(metadata)
summary_jobs, summary_drafts = summary_job_tables(metadata)
cash_slot_names = reference_table(metadata)
cash_slot_corrections = correction_table(metadata)


search_aliases = sa.Table(
    "search_aliases",
    metadata,
    sa.Column("id", sa.Text, primary_key=True),
    sa.Column("term", sa.Text, nullable=False),
    sa.Column("normalized_term", sa.Text, nullable=False, unique=True),
    sa.Column("also_find", JSONB, nullable=False),
    sa.Column("exclude_terms", JSONB, nullable=False, server_default="[]"),
    sa.Column("builtin", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.Column("enabled", sa.Boolean, nullable=False, server_default=sa.true()),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint("normalized_term <> ''", name="nonempty_alias_term"),
    sa.CheckConstraint(
        "jsonb_typeof(also_find) = 'array' AND jsonb_array_length(also_find) > 0",
        name="nonempty_alias_alternatives",
    ),
    sa.CheckConstraint(
        "jsonb_typeof(exclude_terms) = 'array'", name="alias_exclusions_array"
    ),
)

search_category_terms = sa.Table(
    "search_category_terms",
    metadata,
    sa.Column("id", sa.Text, primary_key=True),
    sa.Column("term", sa.Text, nullable=False),
    sa.Column("normalized_term", sa.Text, nullable=False, unique=True),
    sa.Column("category", sa.Text, nullable=False),
    sa.Column("builtin", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.Column("enabled", sa.Boolean, nullable=False, server_default=sa.true()),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint("normalized_term <> ''", name="nonempty_category_term"),
    sa.CheckConstraint(
        "category IN (" + ",".join(repr(v) for v in FINE_CLASSES) + ")",
        name="known_term_category",
    ),
)


notice_alerts = sa.Table(
    "notice_alerts",
    metadata,
    sa.Column("url", sa.Text, primary_key=True),
    sa.Column("current_title", sa.Text, nullable=False),
    sa.Column("published_date", sa.Date, nullable=False),
    sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("last_notified_title", sa.Text),
    sa.Column("state", sa.Text, nullable=False),
    sa.Column("attempts", sa.Integer, nullable=False, server_default="0"),
    sa.Column("last_error", sa.Text),
    sa.Column("last_sent_at", sa.DateTime(timezone=True)),
    sa.Column("is_update", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.Column("next_attempt_at", sa.DateTime(timezone=True)),
    sa.CheckConstraint(
        "state IN ('skipped', 'pending', 'sent', 'failed')", name="known_alert_state"
    ),
    sa.CheckConstraint("attempts BETWEEN 0 AND 5", name="bounded_alert_attempts"),
)

notice_alert_state = sa.Table(
    "notice_alert_state",
    metadata,
    sa.Column("id", sa.Integer, primary_key=True),
    sa.Column("initialized_at", sa.DateTime(timezone=True)),
    sa.Column("last_checked_at", sa.DateTime(timezone=True)),
    sa.Column("last_error", sa.Text),
    sa.Column("retry_until", sa.DateTime(timezone=True)),
    sa.CheckConstraint("id = 1", name="singleton_alert_state"),
)


notices = sa.Table(
    "notices",
    metadata,
    identifier(primary_key=True),
    sa.Column("url", sa.Text, nullable=False, unique=True),
    sa.Column("title", sa.Text, nullable=False),
    sa.Column("kind", sa.Text, nullable=False),
)

calendar_exports = sa.Table(
    "calendar_exports",
    metadata,
    identifier("activity_id", primary_key=True),
    sa.Column("version", sa.Text, nullable=False),
    sa.Column("reminder_versions", JSONB, nullable=False),
    sa.Column("exported_at", sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(["activity_id"], ["activities.id"]),
    sa.CheckConstraint(
        "jsonb_typeof(reminder_versions) = 'object'", name="reminder_versions_object"
    ),
)

notice_rule_versions = sa.Table(
    "notice_rule_versions",
    metadata,
    identifier("notice_id", primary_key=True),
    sa.Column("rule_version", sa.Text, nullable=False),
    sa.ForeignKeyConstraint(["notice_id"], ["notices.id"]),
    sa.CheckConstraint(
        "rule_version IN ('node', 'v1', 'v2')", name="known_rule_version"
    ),
)

notice_rule_upgrades = sa.Table(
    "notice_rule_upgrades",
    metadata,
    identifier("notice_id", primary_key=True),
    sa.Column("from_version", sa.Text, nullable=False),
    sa.Column("to_version", sa.Text, nullable=False),
    sa.Column(
        "upgraded_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.now(),
    ),
    sa.ForeignKeyConstraint(["notice_id"], ["notices.id"]),
    sa.CheckConstraint("from_version = 'v1' AND to_version = 'v2'", name="v1_to_v2"),
)

source_snapshots = sa.Table(
    "source_snapshots",
    metadata,
    identifier(primary_key=True),
    identifier("notice_id", nullable=True),
    sa.Column("filename", sa.Text, nullable=False),
    sa.Column("sha256", sa.String(64), nullable=False),
    sa.Column("html", sa.LargeBinary, nullable=False),
    sa.Column("captured_at", sa.DateTime(timezone=True)),
    sa.ForeignKeyConstraint(["notice_id"], ["notices.id"]),
    sa.UniqueConstraint("notice_id", "filename", "sha256"),
    sa.UniqueConstraint("id", "notice_id"),
)

model_calls = sa.Table(
    "model_calls",
    metadata,
    sa.Column("run_id", sa.Text, primary_key=True),
    sa.Column("target_key", sa.Text, primary_key=True),
    sa.Column("attempt_number", sa.Integer, primary_key=True),
    sa.Column("purpose", sa.Text, nullable=False),
    sa.Column("key_source", sa.Text, nullable=False, server_default="網站"),
    sa.Column("method_id", sa.Text),
    sa.Column("provider", sa.Text, nullable=False),
    sa.Column("configured_model", sa.Text, nullable=False),
    sa.Column("actual_model", sa.Text),
    sa.Column("fallback", sa.Boolean, nullable=False),
    sa.Column("retry", sa.Integer, nullable=False),
    sa.Column("success", sa.Boolean, nullable=False),
    sa.Column("http_status", sa.Integer),
    sa.Column("error_type", sa.Text),
    sa.Column("service_code", sa.Text),
    sa.Column("error_message", sa.String(500)),
    sa.Column("input_tokens", sa.BigInteger),
    sa.Column("output_tokens", sa.BigInteger),
    sa.Column("reasoning_tokens", sa.BigInteger),
    sa.Column("total_tokens", sa.BigInteger),
    sa.Column("duration_ms", sa.Float),
    sa.Column("retry_delay_seconds", sa.Float),
    sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("time_precision", sa.Text, nullable=False),
    sa.Column("input_hash", sa.Text),
    sa.Column("input_chars", sa.Integer),
    sa.Index("ix_model_calls_occurred_at", "occurred_at"),
)

qa_questions = sa.Table(
    "qa_questions",
    metadata,
    sa.Column("id", sa.Text, primary_key=True),
    sa.Column("question", sa.Text, nullable=False),
    sa.Column("include_all", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.Column("step", sa.Text, nullable=False, server_default="queued"),
    sa.Column("activity_id", sa.Text),
    sa.Column("status", sa.Text, nullable=False),
    sa.Column("asked_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("completed_at", sa.DateTime(timezone=True)),
    sa.Column("answer", JSONB),
    sa.Column("incomplete", sa.Boolean),
    sa.Column("refused", sa.Boolean),
    sa.Column("reason", sa.Text),
    sa.Column("candidates", JSONB, nullable=False, server_default="[]"),
    sa.Column("error_type", sa.Text),
    sa.Column("error_message", sa.String(500)),
    sa.Column("key_source", sa.Text, nullable=False),
    sa.Column("now", sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint(
        "status IN ('pending', 'running', 'done', 'failed')", name="known_qa_status"
    ),
    sa.CheckConstraint(
        "step IN ('queued', 'searching', 'thinking', 'done', 'failed')",
        name="known_qa_step",
    ),
    sa.CheckConstraint("key_source IN ('網站', '自備')", name="known_qa_key_source"),
    sa.CheckConstraint(
        "char_length(question) BETWEEN 1 AND 300", name="qa_question_length"
    ),
    sa.Index("ix_qa_questions_asked_at", "asked_at"),
)

qa_daily_usage = sa.Table(
    "qa_daily_usage",
    metadata,
    sa.Column("day", sa.Date, primary_key=True),
    sa.Column("used", sa.Integer, nullable=False),
    sa.CheckConstraint("used >= 0", name="qa_usage_nonnegative"),
)

hidden_notice_skips = sa.Table(
    "hidden_notice_skips",
    metadata,
    sa.Column("url", sa.Text, primary_key=True),
    sa.Column("title", sa.Text, nullable=False),
    sa.Column("sources", JSONB, nullable=False),
    sa.Column("skipped", sa.Boolean, nullable=False),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
)


notice_registry = sa.Table(
    "notice_registry",
    metadata,
    identifier("notice_id", primary_key=True),
    sa.Column("checked_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("published_date", sa.Date),
    identifier("snapshot_id"),
    sa.Column("attempts", sa.Integer, nullable=False),
    sa.Column("result", JSONB, nullable=False),
    sa.ForeignKeyConstraint(["notice_id"], ["notices.id"]),
    sa.ForeignKeyConstraint(
        ["snapshot_id", "notice_id"],
        ["source_snapshots.id", "source_snapshots.notice_id"],
    ),
    sa.CheckConstraint("attempts > 0", name="positive_attempts"),
    sa.Index("ix_notice_registry_checked", "checked_at", "notice_id"),
)

notice_imports = sa.Table(
    "notice_imports",
    metadata,
    sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
    identifier("notice_id", nullable=False),
    sa.Column("attempt", sa.Integer, nullable=False),
    sa.Column("checked_at", sa.DateTime(timezone=True), nullable=False),
    identifier("snapshot_id"),
    sa.Column("result", JSONB, nullable=False),
    sa.Column("error_type", sa.Text),
    sa.Column("error_message", sa.Text),
    sa.Column("traceback", sa.Text),
    sa.ForeignKeyConstraint(["notice_id"], ["notices.id"]),
    sa.ForeignKeyConstraint(
        ["snapshot_id", "notice_id"],
        ["source_snapshots.id", "source_snapshots.notice_id"],
    ),
    sa.UniqueConstraint("notice_id", "attempt"),
    sa.CheckConstraint("attempt > 0", name="positive_attempt"),
)

discovery_runs = sa.Table(
    "discovery_runs",
    metadata,
    sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
    sa.Column("checked_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("start_date", sa.Date, nullable=False),
    sa.Column("end_date", sa.Date, nullable=False),
    *[
        sa.Column(name, sa.Integer, nullable=False)
        for name in (
            "pages",
            "candidate_count",
            "selected_count",
            "saved_count",
            "changed_count",
        )
    ],
    *[
        sa.Column(name, sa.Text)
        for name in ("error_type", "error_message", "traceback", "public_message")
    ],
)

notice_jobs = sa.Table(
    "notice_jobs",
    metadata,
    identifier("notice_id", primary_key=True),
    sa.Column("run_id", sa.BigInteger, nullable=False),
    sa.Column("published_date", sa.Date),
    sa.Column("state", sa.Text, nullable=False),
    sa.Column("priority", sa.Integer, nullable=False),
    sa.Column("queued_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("attempts", sa.Integer, nullable=False),
    sa.Column("saved", sa.Boolean, nullable=False),
    *[
        sa.Column(name, sa.Text)
        for name in ("error_type", "error_message", "traceback", "public_message")
    ],
    sa.ForeignKeyConstraint(["notice_id"], ["notices.id"]),
    sa.ForeignKeyConstraint(["run_id"], ["discovery_runs.id"]),
    sa.CheckConstraint("state IN ('pending','done','failed','removed')", name="state"),
    sa.CheckConstraint("attempts >= 0", name="attempts"),
    sa.Index("ix_notice_jobs_work", "state", "priority", "queued_at", "notice_id"),
)

activities = sa.Table(
    "activities",
    metadata,
    identifier(primary_key=True),
    identifier("notice_id", nullable=False),
    identifier("snapshot_id", nullable=False),
    sa.Column("title", sa.Text, nullable=False),
    sa.Column("catalog_order", sa.Integer),
    sa.Column("needs_reanalysis", sa.Boolean, nullable=False),
    sa.Column("source_fingerprint", sa.String(64), nullable=False),
    sa.Column("result_fingerprint", sa.String(64), nullable=False),
    sa.ForeignKeyConstraint(["notice_id"], ["notices.id"]),
    sa.ForeignKeyConstraint(
        ["snapshot_id", "notice_id"],
        ["source_snapshots.id", "source_snapshots.notice_id"],
    ),
)

activity_versions = sa.Table(
    "activity_versions",
    metadata,
    identifier(primary_key=True),
    identifier("activity_id", nullable=False),
    identifier("snapshot_id", nullable=False),
    sa.Column("payload", JSONB, nullable=False),
    sa.Column("note_context", JSONB),
    sa.Column("image_context", JSONB(none_as_null=True)),
    sa.Column("watch_context", JSONB),
    sa.Column("source_fingerprint", sa.String(64), nullable=False),
    sa.Column("result_fingerprint", sa.String(64), nullable=False),
    sa.ForeignKeyConstraint(["activity_id"], ["activities.id"]),
    sa.ForeignKeyConstraint(["snapshot_id"], ["source_snapshots.id"]),
    sa.UniqueConstraint("id", "activity_id", "snapshot_id"),
)

original_blocks = sa.Table(
    "original_blocks",
    metadata,
    identifier(primary_key=True),
    identifier("snapshot_id", nullable=False),
    identifier("source_id", nullable=False),
    sa.Column("kind", sa.Text, nullable=False),
    sa.Column("text", sa.Text, nullable=False),
    sa.Column("structure", JSONB, nullable=False),
    sa.ForeignKeyConstraint(["snapshot_id"], ["source_snapshots.id"]),
    sa.UniqueConstraint("snapshot_id", "source_id"),
    sa.UniqueConstraint("id", "snapshot_id"),
)

activity_blocks = sa.Table(
    "activity_blocks",
    metadata,
    identifier("activity_id", primary_key=True),
    identifier("activity_version_id", primary_key=True),
    identifier("snapshot_id", primary_key=True),
    identifier("source_id", primary_key=True),
    identifier("block_id", nullable=False),
    sa.ForeignKeyConstraint(["activity_id"], ["activities.id"]),
    sa.ForeignKeyConstraint(
        ["activity_version_id", "activity_id", "snapshot_id"],
        [
            "activity_versions.id",
            "activity_versions.activity_id",
            "activity_versions.snapshot_id",
        ],
    ),
    sa.ForeignKeyConstraint(
        ["block_id", "snapshot_id"],
        ["original_blocks.id", "original_blocks.snapshot_id"],
    ),
)

methods = sa.Table(
    "methods",
    metadata,
    identifier(primary_key=True),
    identifier("activity_id", nullable=False),
    sa.Column("title", sa.Text, nullable=False),
    sa.ForeignKeyConstraint(["activity_id"], ["activities.id"]),
    sa.UniqueConstraint("id", "activity_id"),
)

method_versions = sa.Table(
    "method_versions",
    metadata,
    identifier("method_id", primary_key=True),
    identifier("activity_version_id", primary_key=True),
    identifier("activity_id", nullable=False),
    identifier("snapshot_id", nullable=False),
    sa.ForeignKeyConstraint(["method_id"], ["methods.id"]),
    sa.ForeignKeyConstraint(
        ["activity_version_id", "activity_id", "snapshot_id"],
        [
            "activity_versions.id",
            "activity_versions.activity_id",
            "activity_versions.snapshot_id",
        ],
    ),
    sa.UniqueConstraint("method_id", "activity_version_id", "activity_id"),
)

method_blocks = sa.Table(
    "method_blocks",
    metadata,
    identifier("method_id", primary_key=True),
    identifier("activity_version_id", primary_key=True),
    identifier("activity_id", nullable=False),
    identifier("snapshot_id", primary_key=True),
    identifier("source_id", primary_key=True),
    sa.Column("role", sa.Text, nullable=False),
    sa.ForeignKeyConstraint(["method_id"], ["methods.id"]),
    sa.ForeignKeyConstraint(
        ["method_id", "activity_version_id", "activity_id"],
        [
            "method_versions.method_id",
            "method_versions.activity_version_id",
            "method_versions.activity_id",
        ],
    ),
    sa.ForeignKeyConstraint(
        ["activity_id", "activity_version_id", "snapshot_id", "source_id"],
        [
            "activity_blocks.activity_id",
            "activity_blocks.activity_version_id",
            "activity_blocks.snapshot_id",
            "activity_blocks.source_id",
        ],
    ),
)

processing_runs = sa.Table(
    "processing_runs",
    metadata,
    identifier(primary_key=True),
    identifier("snapshot_id", nullable=False),
    sa.Column("provider", sa.Text, nullable=False),
    sa.Column("model", sa.Text, nullable=False),
    sa.Column("processed_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("input_version", sa.String(64), nullable=False),
    sa.Column("output_fingerprint", sa.String(64), nullable=False),
    sa.Column("outcome", sa.Text, nullable=False),
    sa.ForeignKeyConstraint(["snapshot_id"], ["source_snapshots.id"]),
    sa.UniqueConstraint("id", "snapshot_id"),
)

facts = sa.Table(
    "facts",
    metadata,
    identifier(primary_key=True),
    identifier("run_id", nullable=False),
    identifier("activity_version_id", nullable=False),
    identifier("activity_id", nullable=False),
    identifier("method_id", nullable=False),
    identifier("snapshot_id", nullable=False),
    identifier("source_id", nullable=False),
    sa.Column("kind", sa.Text, nullable=False),
    sa.Column("text", sa.Text, nullable=False),
    sa.ForeignKeyConstraint(
        ["run_id", "snapshot_id"], ["processing_runs.id", "processing_runs.snapshot_id"]
    ),
    sa.ForeignKeyConstraint(["method_id"], ["methods.id"]),
    sa.ForeignKeyConstraint(
        ["method_id", "activity_version_id", "activity_id"],
        [
            "method_versions.method_id",
            "method_versions.activity_version_id",
            "method_versions.activity_id",
        ],
    ),
    sa.ForeignKeyConstraint(
        ["activity_id", "activity_version_id", "snapshot_id", "source_id"],
        [
            "activity_blocks.activity_id",
            "activity_blocks.activity_version_id",
            "activity_blocks.snapshot_id",
            "activity_blocks.source_id",
        ],
    ),
)

facts.append_constraint(
    sa.UniqueConstraint(
        "id",
        "activity_version_id",
        "activity_id",
        "snapshot_id",
        name="uq_facts_summary_binding",
    )
)

method_summaries = sa.Table(
    "method_summaries",
    metadata,
    identifier(primary_key=True),
    identifier("run_id", nullable=False),
    identifier("method_id", nullable=False),
    identifier("activity_version_id", nullable=False),
    identifier("activity_id", nullable=False),
    identifier("snapshot_id", nullable=False),
    sa.Column("input_hash", sa.String(64), nullable=False),
    sa.Column("split_hash", sa.String(64), nullable=False),
    sa.Column("prompt_version", sa.Text, nullable=False),
    sa.Column("prompt_hash", sa.String(64), nullable=False),
    sa.Column("status", sa.Text, nullable=False),
    sa.Column("input", JSONB, nullable=False),
    sa.Column("fact_ids", JSONB, nullable=False),
    sa.Column("missing_information", sa.Text, nullable=False),
    sa.Column("trace", JSONB, nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint("status IN ('generated', 'no_text')", name="summary_status"),
    sa.ForeignKeyConstraint(
        ["run_id", "snapshot_id"], ["processing_runs.id", "processing_runs.snapshot_id"]
    ),
    sa.ForeignKeyConstraint(
        ["method_id", "activity_version_id", "activity_id"],
        [
            "method_versions.method_id",
            "method_versions.activity_version_id",
            "method_versions.activity_id",
        ],
    ),
)

fact_sources = sa.Table(
    "fact_sources",
    metadata,
    identifier("fact_id", primary_key=True),
    identifier("source_id", primary_key=True),
    identifier("activity_version_id", nullable=False),
    identifier("activity_id", nullable=False),
    identifier("snapshot_id", nullable=False),
    sa.Column("position", sa.Integer, nullable=False),
    sa.UniqueConstraint("fact_id", "position"),
    sa.CheckConstraint("position >= 0", name="citation_position"),
    sa.ForeignKeyConstraint(
        ["fact_id", "activity_version_id", "activity_id", "snapshot_id"],
        [
            "facts.id",
            "facts.activity_version_id",
            "facts.activity_id",
            "facts.snapshot_id",
        ],
    ),
    sa.ForeignKeyConstraint(
        ["activity_id", "activity_version_id", "snapshot_id", "source_id"],
        [
            "activity_blocks.activity_id",
            "activity_blocks.activity_version_id",
            "activity_blocks.snapshot_id",
            "activity_blocks.source_id",
        ],
    ),
)

rewards = sa.Table(
    "rewards",
    metadata,
    identifier(primary_key=True),
    identifier("activity_version_id", nullable=False),
    identifier("method_id", nullable=False),
    identifier("activity_id", nullable=False),
    identifier("snapshot_id", nullable=False),
    identifier("source_id"),
    sa.Column("name", sa.Text, nullable=False),
    sa.Column("category", sa.Text),
    sa.Column("condition", sa.Text),
    sa.Column("quantity", sa.Text),
    sa.Column("group_name", sa.Text),
    sa.Column("search_context", JSONB),
    sa.ForeignKeyConstraint(["method_id"], ["methods.id"]),
    sa.ForeignKeyConstraint(
        ["method_id", "activity_version_id", "activity_id"],
        [
            "method_versions.method_id",
            "method_versions.activity_version_id",
            "method_versions.activity_id",
        ],
    ),
    sa.ForeignKeyConstraint(
        ["activity_id", "activity_version_id", "snapshot_id", "source_id"],
        [
            "activity_blocks.activity_id",
            "activity_blocks.activity_version_id",
            "activity_blocks.snapshot_id",
            "activity_blocks.source_id",
        ],
    ),
)

periods = sa.Table(
    "periods",
    metadata,
    identifier(primary_key=True),
    identifier("activity_version_id", nullable=False),
    identifier("activity_id", nullable=False),
    identifier("method_id"),
    identifier("reward_id"),
    identifier("snapshot_id", nullable=False),
    identifier("source_id"),
    # NULL means legacy data must be replayed before querying temporal states.
    sa.Column("source_present", sa.Boolean),
    sa.Column("search_context", JSONB),
    sa.Column("kind", sa.Text, nullable=False),
    sa.Column("start_date", sa.Date),
    sa.Column("end_date", sa.Date),
    sa.Column("start_at", sa.DateTime(timezone=True)),
    sa.Column("end_at", sa.DateTime(timezone=True)),
    sa.Column("data", JSONB, nullable=False),
    sa.ForeignKeyConstraint(["activity_id"], ["activities.id"]),
    sa.ForeignKeyConstraint(["method_id"], ["methods.id"]),
    sa.ForeignKeyConstraint(
        ["method_id", "activity_version_id", "activity_id"],
        [
            "method_versions.method_id",
            "method_versions.activity_version_id",
            "method_versions.activity_id",
        ],
    ),
    sa.ForeignKeyConstraint(["reward_id"], ["rewards.id"]),
    sa.ForeignKeyConstraint(
        ["activity_id", "activity_version_id", "snapshot_id", "source_id"],
        [
            "activity_blocks.activity_id",
            "activity_blocks.activity_version_id",
            "activity_blocks.snapshot_id",
            "activity_blocks.source_id",
        ],
    ),
)

correction_versions = sa.Table(
    "correction_versions",
    metadata,
    sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
    identifier("activity_id", nullable=False),
    identifier("method_id"),
    sa.Column("method_title", sa.Text, nullable=False),
    sa.Column("field", sa.Text, nullable=False),
    sa.Column("text", sa.Text, nullable=False),
    sa.Column("action", sa.Text, nullable=False),
    sa.Column("baseline", JSONB, nullable=False),
    sa.Column("origin", sa.Text, nullable=False),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.now(),
    ),
    sa.CheckConstraint(
        "action IN ('save','remove','confirm','restore')", name="action"
    ),
    sa.CheckConstraint("origin IN ('web','node')", name="origin"),
    sa.ForeignKeyConstraint(["activity_id"], ["activities.id"]),
    sa.ForeignKeyConstraint(["method_id"], ["methods.id"]),
    sa.Index("ix_correction_versions_scope", "activity_id", "method_id", "field", "id"),
)

infographic_images, infographic_defaults, infographic_palettes = storage_tables(
    metadata
)

infographic_versions = sa.Table(
    "infographic_versions",
    metadata,
    sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
    identifier("activity_id", nullable=False),
    sa.Column("big_number", sa.Text, nullable=False),
    sa.Column("number_label", sa.Text, nullable=False),
    sa.Column("advice", sa.Text, nullable=False),
    sa.Column("selected_rewards", JSONB, nullable=False),
    sa.Column("document", JSONB(none_as_null=True)),
    sa.Column("selected_methods", JSONB(none_as_null=True), nullable=True),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.now(),
    ),
    sa.ForeignKeyConstraint(["activity_id"], ["activities.id"]),
    sa.CheckConstraint("char_length(big_number) <= 8", name="big_number_length"),
    sa.CheckConstraint("char_length(number_label) <= 12", name="number_label_length"),
    sa.CheckConstraint("char_length(advice) <= 40", name="advice_length"),
    sa.CheckConstraint(
        "jsonb_typeof(selected_rewards) = 'array' AND "
        "jsonb_array_length(selected_rewards) <= 5",
        name="selected_rewards_limit",
    ),
    sa.Index("ix_infographic_versions_activity", "activity_id", "id"),
)

image_assets = sa.Table(
    "image_assets",
    metadata,
    identifier("sha256", primary_key=True),
    sa.Column("content", sa.LargeBinary, nullable=False),
    sa.Column("mime", sa.Text),
)

image_records = sa.Table(
    "image_records",
    metadata,
    sa.Column("url", sa.Text, primary_key=True),
    identifier("asset_sha256"),
    sa.Column("version", sa.Text),
    sa.Column("selected", sa.Boolean),
    sa.Column("selected_for", JSONB(none_as_null=True)),
    sa.Column("appearance", sa.Text),
    sa.Column("verified_text", JSONB(none_as_null=True)),
    sa.ForeignKeyConstraint(["asset_sha256"], ["image_assets.sha256"]),
)

image_links = sa.Table(
    "image_links",
    metadata,
    identifier(primary_key=True),
    identifier("block_id"),
    identifier("method_id"),
    sa.Column("url", sa.Text, nullable=False),
    identifier("asset_sha256"),
    sa.ForeignKeyConstraint(["block_id"], ["original_blocks.id"]),
    sa.ForeignKeyConstraint(["method_id"], ["methods.id"]),
    sa.ForeignKeyConstraint(["asset_sha256"], ["image_assets.sha256"]),
    sa.CheckConstraint("(block_id IS NULL) <> (method_id IS NULL)", name="one_owner"),
)

import_batches = sa.Table(
    "import_batches",
    metadata,
    identifier("sha256", primary_key=True),
    sa.Column("report", JSONB, nullable=False),
)

# User-owned watches have no foreign keys to imported data.
watches = sa.Table(
    "watches",
    metadata,
    identifier(primary_key=True),
    sa.Column("kind", sa.Text, nullable=False),
    sa.Column("label", sa.Text, nullable=False),
    sa.Column("version", sa.Text, nullable=False),
    sa.Column("seen_version", sa.Text, nullable=False),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.now(),
    ),
    sa.CheckConstraint("kind IN ('activity', 'reward')", name="kind"),
)


# Manual split history is user-owned; imported reviews remain separate.
split_versions = sa.Table(
    "split_versions",
    metadata,
    sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
    identifier("notice_id", nullable=False),
    identifier("snapshot_id", nullable=False),
    sa.Column("fingerprint", sa.Text, nullable=False),
    sa.Column("entries", JSONB, nullable=False),
    sa.Column("action", sa.Text, nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(["notice_id"], ["notices.id"]),
    sa.ForeignKeyConstraint(
        ["snapshot_id", "notice_id"],
        ["source_snapshots.id", "source_snapshots.notice_id"],
    ),
    sa.CheckConstraint("action IN ('add','adjust','remove','restore')", name="action"),
    sa.Index("ix_split_versions_notice", "notice_id", "id"),
)
imported_split_reviews = sa.Table(
    "imported_split_reviews",
    metadata,
    identifier("notice_id", primary_key=True),
    identifier("snapshot_id", nullable=False),
    sa.Column("entries", JSONB, nullable=False),
    sa.ForeignKeyConstraint(["notice_id"], ["notices.id"]),
    sa.ForeignKeyConstraint(
        ["snapshot_id", "notice_id"],
        ["source_snapshots.id", "source_snapshots.notice_id"],
    ),
)
watch_sources = sa.Table(
    "watch_sources",
    metadata,
    identifier("watch_id", primary_key=True),
    identifier("activity_id", nullable=False),
    identifier("method_id"),
    sa.ForeignKeyConstraint(["watch_id"], ["watches.id"], ondelete="CASCADE"),
    sa.ForeignKeyConstraint(["activity_id"], ["activities.id"]),
    sa.ForeignKeyConstraint(["method_id"], ["methods.id"]),
)

retrieval_vectors = sa.Table(
    "retrieval_vectors",
    metadata,
    identifier(primary_key=True),
    identifier("method_id", nullable=False),
    identifier("activity_id", nullable=False),
    identifier("activity_version_id", nullable=False),
    identifier("block_id"),
    sa.Column("model_name", sa.Text, nullable=False),
    sa.Column("model_revision", sa.Text, nullable=False),
    sa.Column("composition", sa.Text, nullable=False),
    sa.Column("text_hash", sa.String(64), nullable=False),
    sa.Column("fallback", sa.Boolean, nullable=False),
    sa.Column("document_order", sa.Integer, nullable=False),
    sa.Column("embedding", Vector(), nullable=False),
    sa.ForeignKeyConstraint(["method_id"], ["methods.id"]),
    sa.ForeignKeyConstraint(["block_id"], ["original_blocks.id"]),
    sa.ForeignKeyConstraint(
        ["method_id", "activity_version_id", "activity_id"],
        [
            "method_versions.method_id",
            "method_versions.activity_version_id",
            "method_versions.activity_id",
        ],
    ),
    sa.CheckConstraint("composition IN ('method', 'block')", name="composition"),
    sa.Index(
        "ix_retrieval_vectors_model", "model_name", "model_revision", "composition"
    ),
)


recurrence_anchors = recurrence_table(metadata)
routine_matches, routine_choices = routine_tables(metadata)
